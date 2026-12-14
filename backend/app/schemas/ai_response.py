"""定义 AI 返回的 JSON 数据对应的 Pydantic 模型。

这些模型用于在业务逻辑消费之前，对 AI 的输出进行校验。
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator

from app.schemas.card_diagram import (
    CARD_BRIEF_MAX,
    CARD_TOTAL_MAX,
    CardDiagram,
    card_text_lengths,
    strip_legacy_diagram_icons,
)
from app.schemas.outline import DepthOptionResponse

# ---------------------------------------------------------------------------
# Outline
# ---------------------------------------------------------------------------


class DepthDialogueResponse(BaseModel):
    """深度选择对话响应，包含可选的深度选项列表。

    Tier count and slug uniqueness are hard-guarded here; violations go through
    ai_call's built-in schema-retry loop (the error is fed back to the model).
    """

    options: list[DepthOptionResponse]

    @model_validator(mode="after")
    def _check_options(self) -> "DepthDialogueResponse":
        if not 3 <= len(self.options) <= 6:
            raise ValueError(f"必须生成 3-6 个深度档位(当前 {len(self.options)} 个), 按主题宽窄决定数量")
        slugs = [opt.depth_type for opt in self.options]
        dupes = sorted({s for s in slugs if slugs.count(s) > 1})
        if dupes:
            raise ValueError(f"深度档位 slug 必须唯一, 重复: {', '.join(dupes)}")
        return self


class KpReferenceAI(BaseModel):
    """章节知识点生成 Agent 附带的单条参考链接（内部结构）。

    宽松校验: scheme/去重/上限/截断等规范化在 kp_references.normalize_reference_links
    与调用方的 seen-URL 过滤中完成，模型输出的垃圾在此层不拦截。
    """

    url: str
    note: str | None = None


class _OutlineKP(BaseModel):
    """大纲中的单个知识点（内部结构）。"""

    title: str
    description: str = ""
    question_context: dict = Field(default_factory=dict)
    references: list[KpReferenceAI] = Field(default_factory=list)
    material_references: list[str] = Field(default_factory=list, max_length=100)


class _OutlineChapter(BaseModel):
    """大纲中的单个章节（内部结构），包含多个知识点。"""

    title: str
    description: str = ""
    knowledge_points: list[_OutlineKP]


class OutlineGenerationResponse(BaseModel):
    """AI 生成的大纲响应，包含章节与知识点列表。"""

    chapters: list[_OutlineChapter]


class ChapterSkeletonItem(BaseModel):
    """两步生成第一步返回的单个章节骨架。"""

    title: str
    description: str = ""


class ChapterSkeletonResponse(BaseModel):
    """两步生成第一步的响应：仅包含章节骨架。"""

    chapters: list[ChapterSkeletonItem]


class ChapterKPGenerationResponse(BaseModel):
    """两步生成第二步的响应：单个章节的知识点列表。"""

    knowledge_points: list[_OutlineKP]


class GoalValidationAIResponse(BaseModel):
    """AI 对学习目标有效性的评估结果。"""

    valid: bool
    reason: str = ""
    suggestion: str = ""


class LessonKpAutoSelectAIResponse(BaseModel):
    """AI 为"小结页预约轻松一课"自动挑选知识点的结果。

    selected_kp_ids 必须是候选集的子集 (调用方会过滤幻觉 id);
    reason 为一句面向用户的中文选点理由。
    """

    selected_kp_ids: list[str] = []
    reason: str = ""


class SessionSummaryAIResponse(BaseModel):
    """AI 生成的会话小结(固定槽位短文本)。

    overall 为一句总评(<=40 字, 必填); highlight/suggestion 各 <=30 字,
    允许为空串(缺失时前端降级为部分渲染)。字数上限由 prompt 约束 +
    服务端截断保证, schema 不设 max_length (避免超长导致整体生成失败)。
    """

    overall: str = Field(min_length=1)
    highlight: str = ""
    suggestion: str = ""


# ---------------------------------------------------------------------------
# Plan
# ---------------------------------------------------------------------------


class _QuestionStrategy(BaseModel):
    """出题策略详情（内部结构）。"""

    difficulty_progression: str = ""
    depth_requirements: str = ""
    coherence_requirements: str = ""
    full_text: str = ""


class PlanGenerationResponse(BaseModel):
    """AI 生成的学习计划响应。"""

    estimated_cycle_days: int = 0
    estimated_completion_date: str = ""  # ISO date string
    total_daily_questions: int = 0
    question_strategy: _QuestionStrategy = Field(default_factory=_QuestionStrategy)
    explanation: str = ""


# ---------------------------------------------------------------------------
# Grading
# ---------------------------------------------------------------------------


class FollowUpResponse(BaseModel):
    """AI 对追问的解答结果。"""

    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)

    response: str = Field(min_length=1, description="给学生的中文解答；完全跑题时，简短说明与当前讨论无关。")
    off_topic: bool = Field(description="仅当学生最新消息与原题、答案、评分及当前讨论完全无关时为 true。")


class DisputeGreetingResponse(BaseModel):
    """AI 生成的追问开场问候语。"""

    greeting: str = ""


# ---------------------------------------------------------------------------
# Question generation
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Guided outline (AI 引导式创建学习目标)
# ---------------------------------------------------------------------------


class GuidedOutlineChatAIResponse(BaseModel):
    """引导式创建对话 Agent 的最终回复(沉默即完成时的正文契约)。"""

    response: str = ""


# ---------------------------------------------------------------------------
# Content summary scheduling (内容摘要调度 / KP 学习快照)
# ---------------------------------------------------------------------------


class DisputeSummaryAIResponse(BaseModel):
    """问一问对话单项摘要 + 出题要求提取 (功能点 dispute_summary)。

    question_requirements: 用户在这场对话中明确提出的、对该知识点未来出题的
    要求。None (字段缺失) = 本次未返回, 调用方保留旧值不覆盖 (失败解耦);
    空列表 = 对话中确实没有要求, 正常覆盖旧值 (撤回语义)。
    元素类型刻意宽松 (Any): 次要字段的垃圾元素由 normalize 静默清理,
    绝不让它触发 schema 重试而拖垮主产物 (摘要) — 失败解耦的延伸。
    """

    summary: str = Field(description="追问对话摘要: 中文单段纯文本, 100-200 字")
    question_requirements: list[Any] | None = Field(
        default=None,
        description="用户在本场对话中明确提出的出题要求列表 (每条 ≤100 字); 没有则为空列表",
    )


class KpSnapshotMergeAIResponse(BaseModel):
    """知识点学习快照合并输出 (功能点 kp_snapshot_update)。

    snapshot = 滚动四标签快照正文; question_requirements = 整合后的完整
    出题要求列表 (上一版 + 新材料整合, 绝不简单累加)。None (字段缺失) =
    保留上一版不覆盖 (失败解耦, 不阻塞快照正文写入); 元素类型宽松同
    DisputeSummaryAIResponse。
    """

    snapshot: str = Field(description="合并后的快照正文: 四标签中文行(掌握趋势/薄弱点与误区/已覆盖内容/未解决疑惑)")
    question_requirements: list[Any] | None = Field(
        default=None,
        description="整合后的完整出题要求列表 (≤5 条, 每条 ≤100 字); 无新信号时原样返回上一版",
    )


# ---------------------------------------------------------------------------
# Guided file materials (引导式创建的文件素材消化)
# ---------------------------------------------------------------------------


class FileDigestAIResponse(BaseModel):
    """文件素材消化输出 (功能点 file_digest, 单发与分段合并共用)。

    digest 是"用户可读 = 实际注入生成 prompt"的同一份产物 (中文 markdown,
    四小节: 文档定位/内容脉络/核心要点/学习建议); compliant=False 表示内容
    不合规, 文件标记失败且不进入任何注入通道。
    """

    digest: str = Field(default="", description="面向用户的中文 markdown 摘要 (<= 1200 字)")
    summary_line: str = Field(default="", description="一句话预览 (<= 60 字)")
    doc_type: str | None = Field(default=None, description="文档类型判断 (教材/考纲/手册/...)")
    compliant: bool = Field(default=True, description="内容是否合规")
    refusal_reason: str | None = Field(default=None, description="不合规时的一句中文说明")


class FileChunkSummaryAIResponse(BaseModel):
    """长文件分段压缩输出 (功能点 file_digest 的 map 阶段)。"""

    summary: str = Field(default="", description="该段的中文压缩摘要 (<= 500 字)")


# ---------------------------------------------------------------------------
# Knowledge card (知识点知识卡片: 生成 / 对话 / 增量滚动摘要)
# ---------------------------------------------------------------------------


class CardSectionAI(BaseModel):
    """知识卡单节 (heading 自由拟定, 形状硬校验; 违规走 ai_call 纠错重试)。"""

    heading: str = Field(min_length=1, description="节标题 (单行)")
    body_markdown: str = Field(min_length=1, max_length=600, description="节正文 (中文 markdown, <=600 字)")


class KnowledgeCardAIResponse(BaseModel):
    """知识卡内容：兼容旧讲义；新版由工具草稿装配，对话修改使用同一协议。"""

    one_liner: str = Field(min_length=1, max_length=80, description="一句话定义 (<=80 字)")
    key_terms: list[str] = Field(
        default_factory=list, max_length=6, description="关键术语 chips (<=6 个, 每个 <=32 字)"
    )
    _material_evidence: dict | None = PrivateAttr(default=None)

    version: int = Field(default=1, ge=1, le=2)
    sections: list[CardSectionAI] = Field(default_factory=list, max_length=6)
    diagram: CardDiagram | None = None
    key_reminder: str = Field(default="", max_length=60)

    @field_validator("diagram", mode="before")
    @classmethod
    def discard_legacy_icons(cls, value):
        return strip_legacy_diagram_icons(value)

    @model_validator(mode="after")
    def validate_card_structure(self) -> "KnowledgeCardAIResponse":
        if self.version == 1:
            if len(self.sections) < 3:
                raise ValueError("旧版知识卡至少3节")
            if self.diagram is not None or self.key_reminder:
                raise ValueError("带图解或关键提醒的知识卡必须使用 version=2")
        else:
            if not self.one_liner.strip():
                raise ValueError("概括不能为空")
            if len(self.sections) > 1 or any(len(s.body_markdown) > 160 for s in self.sections):
                raise ValueError("新版知识卡最多一节160字符的简短解释")
            if len(self.key_terms) > 4 or any(not t.strip() or len(t) > 24 for t in self.key_terms):
                raise ValueError("新版知识卡最多4个关键词，每个1-24字符")
            if not self.diagram and not any(s.body_markdown.strip() for s in self.sections):
                raise ValueError("请提供简短解释或图解")
            brief, total = self.text_lengths()
            if brief > CARD_BRIEF_MAX:
                raise ValueError(f"概览与图解简述超过{CARD_BRIEF_MAX}字符安全上限，请精简")
            if total > CARD_TOTAL_MAX:
                raise ValueError(f"完整知识卡超过{CARD_TOTAL_MAX}字符安全上限，请精简")
        return self

    def text_lengths(self) -> tuple[int, int]:
        return card_text_lengths(
            self.one_liner,
            self.key_terms,
            "".join(s.body_markdown for s in self.sections),
            self.key_reminder,
            self.diagram,
        )


class CardChatReply(BaseModel):
    """卡片对话最终正文契约 (completion_check 校验; 不含 off_topic —
    KP 级持久家教没有可"跑题"的题目边界)。"""

    response: str = ""


class CardChatDigestAIResponse(BaseModel):
    """卡片对话增量滚动摘要输出 (功能点 card_chat_summary)。"""

    digest: str = Field(min_length=1, description="滚动 digest (<=400 字中文, 合并非追加)")
