"""AI 引导式创建学习目标的 Pydantic 请求与响应模型。

引导式创建的中间数据全部存于 guided_outline_drafts / guided_outline_messages,
前端通过 bundle(草稿快照 + 全部消息)轮询与渲染; 卡片内容永远渲染自草稿当前
状态, 消息上的 meta 只决定卡片在时间线中的锚点位置。
"""

from datetime import datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.schemas.outline import DepthOptionResponse

# --- Enums ---


class GuidedCardType(StrEnum):
    """消息时间线中的结构化卡片类型。"""

    depth_pick = "depth_pick"
    outline = "outline"
    time_pick = "time_pick"
    confirm = "confirm"
    files = "files"


class GuidedDraftStatus(StrEnum):
    """草稿生命周期状态。"""

    active = "active"
    committed = "committed"
    abandoned = "abandoned"


class GuidedGenerationStatus(StrEnum):
    """大纲生成状态(与生命周期分列, 前端轮询依据)。"""

    idle = "idle"
    awaiting_confirmation = "awaiting_confirmation"
    generating = "generating"
    revising = "revising"
    completed = "completed"
    failed = "failed"


class GuidedKpStatus(StrEnum):
    """单章知识点生成状态。"""

    queued = "queued"
    pending = "pending"
    processing = "processing"
    completed = "completed"
    failed = "failed"


class GuidedStage(StrEnum):
    """由草稿字段推导的当前所处环节(不落库)。"""

    topic = "topic"
    depth = "depth"
    outline = "outline"
    minutes = "minutes"
    confirm = "confirm"
    done = "done"


class GuidedFileStatus(StrEnum):
    """文件素材处理状态。"""

    parsing = "parsing"
    digesting = "digesting"
    ready = "ready"
    failed = "failed"


# --- Request schemas ---


class GuidedChatRequest(BaseModel):
    """引导对话的单条用户消息。"""

    message: str = Field(min_length=1, max_length=2000)
    request_id: UUID | None = None


class GuidedDepthRequest(BaseModel):
    """深度卡片选择请求(depth_type 为 AI 生成的档位 slug; 合法性由
    apply_depth_choice 校验其必须在草稿的 depth_options 缓存内)。"""

    depth_type: str = Field(min_length=1, max_length=32)


class GuidedMinutesRequest(BaseModel):
    """时长卡片与对话工具共用参数(取值范围对齐 OutlineFinalizeRequest)。"""

    daily_minutes: int = Field(ge=5, le=180)


class GuidedKpNoteRequest(BaseModel):
    """知识点个性化期望(写入 user_note, 空串表示清除)。"""

    kp_id: UUID
    user_note: str = Field(default="", max_length=200)


class GuidedLearningModeRequest(BaseModel):
    """直接保存创建前草稿的学习顺序。"""

    learning_mode: Literal["question_first", "knowledge_first"]


class GuidedPreferencesRequest(BaseModel):
    """目标级学习偏好(整体覆盖式保存)。"""

    style_tags: list[str] = Field(default_factory=list, max_length=5)
    style_note: str | None = Field(default=None, max_length=200)
    general_notes: list[str] = Field(default_factory=list, max_length=5)

    @field_validator("style_tags")
    @classmethod
    def _validate_tags(cls, v: list[str]) -> list[str]:
        cleaned = [t.strip() for t in v if t and t.strip()]
        if any(len(t) > 16 for t in cleaned):
            msg = "风格标签过长(每个不超过 16 字)。"
            raise ValueError(msg)
        return cleaned

    @field_validator("general_notes")
    @classmethod
    def _validate_notes(cls, v: list[str]) -> list[str]:
        cleaned = [n.strip() for n in v if n and n.strip()]
        if any(len(n) > 200 for n in cleaned):
            msg = "备注过长(每条不超过 200 字)。"
            raise ValueError(msg)
        return cleaned


class GuidedRetryRequest(BaseModel):
    """生成失败重试请求(chapter_index 为空时重试全部失败/待生成章节)。"""

    chapter_index: int | None = Field(default=None, ge=0)


class GuidedQuestionCountRequest(BaseModel):
    count: int = Field(ge=1)


class GuidedRetryTurnRequest(BaseModel):
    message_id: UUID


class GuidedFilesNotifyRequest(BaseModel):
    """一批文件上传完成后的通知请求(追加可见用户消息 + 文件卡锚点 + AI 回应轮)。"""

    file_ids: list[UUID] = Field(min_length=1, max_length=10)


class GuidedFileNoteRequest(BaseModel):
    """文件素材补充说明(空串表示清除)。"""

    note: str = Field(default="", max_length=200)


# --- Response schemas ---


class LearningPreferencesResponse(BaseModel):
    """目标级学习偏好。"""

    style_tags: list[str] = Field(default_factory=list)
    style_note: str | None = None
    general_notes: list[str] = Field(default_factory=list)


class GuidedDraftKpResponse(BaseModel):
    """草稿内联知识点(question_context 不外泄, commit 时才落标准表)。"""

    id: UUID
    title: str
    description: str
    order_index: int
    user_note: str | None = None


class GuidedDraftFileResponse(BaseModel):
    """文件素材摘要(卡片行渲染用; 完整消化内容走文件详情端点)。"""

    id: UUID
    filename: str
    file_type: str
    size_bytes: int
    status: GuidedFileStatus
    error_message: str | None = None
    digest_summary: str | None = None
    user_note: str | None = None
    char_count: int = 0
    truncated: bool = False
    created_at: datetime


class GuidedFileSectionResponse(BaseModel):
    """文件分节索引条目(详情页展示, 供理解素材结构)。"""

    index: int
    label: str


class GuidedFileDetailResponse(BaseModel):
    """文件素材详情(点击卡片行打开的底部弹层数据源)。"""

    id: UUID
    filename: str
    file_type: str
    size_bytes: int
    status: GuidedFileStatus
    error_message: str | None = None
    digest: str | None = None
    digest_summary: str | None = None
    user_note: str | None = None
    char_count: int = 0
    truncated: bool = False
    sections: list[GuidedFileSectionResponse] = Field(default_factory=list)
    created_at: datetime


class GuidedDraftChapterResponse(BaseModel):
    """草稿章节(含每章知识点生成状态)。"""

    index: int
    title: str
    description: str
    kp_status: GuidedKpStatus
    kp_error: str | None = None
    knowledge_points: list[GuidedDraftKpResponse] = Field(default_factory=list)


class GuidedDraftResponse(BaseModel):
    """草稿完整快照。"""

    id: UUID
    status: GuidedDraftStatus
    stage: GuidedStage
    domain: str | None = None
    depth_type: str | None = None
    recommended_depth: str | None = None
    depth_options: list[DepthOptionResponse] | None = None
    depth_options_status: str = "none"
    chapters: list[GuidedDraftChapterResponse] | None = None
    generation_status: GuidedGenerationStatus = GuidedGenerationStatus.idle
    revision: int = 0
    daily_minutes: int | None = None
    initial_question_count: int | None = None
    first_question_preview: dict[str, int] | None = None
    preferences: LearningPreferencesResponse = Field(default_factory=LearningPreferencesResponse)
    preferences_acknowledged: bool = False
    learning_mode: str = "question_first"
    files: list[GuidedDraftFileResponse] = Field(default_factory=list)
    committed_outline_id: UUID | None = None
    created_at: datetime
    updated_at: datetime


class GuidedMessageResponse(BaseModel):
    """对话消息(meta.card 标记卡片锚点)。"""

    id: UUID
    seq: int
    role: Literal["user", "ai"]
    content: str
    meta: dict | None = None
    created_at: datetime


class GuidedBundleResponse(BaseModel):
    """草稿快照 + 全部消息(所有端点的统一响应)。"""

    draft: GuidedDraftResponse
    messages: list[GuidedMessageResponse]
    turn: dict | None = None


class GuidedGeneratePointsRequest(BaseModel):
    revision: int = Field(ge=0)
