"""AI 引导式创建学习目标草稿模型。

GuidedOutlineDraft 对应一次引导式创建会话(每用户至多一条 active), 全程只写
本表与 GuidedOutlineMessage, outlines 表零接触, 首页不会看到半成品; 用户最终
确认后由 commit 单事务一次性物化为标准的 Outline / KnowledgePoint / Plan 行,
章节结构、逐章知识点和最终建目标分别交付；每一阶段先预留，再随结果结算。

单进程假设: 后台生成任务的注册表在内存中(与 outline_service._outline_kp_status
同一约定), 服务重启后由 recover_stale_generation 将中断的生成标记为 failed,
用户可在卡片上重试。
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    false,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class GuidedOutlineDraft(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """一次 AI 引导式创建学习目标的草稿。

    字段说明:
    - user_id: 归属用户(部分唯一索引保证每用户至多一条 active 草稿)
    - status: 生命周期 active(进行中) / committed(已提交) / abandoned(已放弃)
    - domain: 学习主题(set_title 工具校验通过后写入)
    - depth_type: 已选深度档位 slug(卡片选择 REST 动作写入; AI 按主题自由生成)
    - recommended_depth: AI 推荐的深度档位 slug(前端渲染"推荐"角标)
    - depth_options_json: 深度选项缓存(AI 按主题生成 3-6 档, 每项 {depth_type, label, description, estimated_duration})
    - depth_options_status: 深度选项状态 none / generating / ready / failed
    - chapters_json: 章节草稿(内联知识点 + 每章生成状态), 形状:
        [{title, description, kp_status, kp_error,
          knowledge_points: [{id, title, description, order_index,
                              question_context, user_note, references}]}]
      其中知识点 id 在生成时分配(uuid4 字符串), commit 时复用为 KnowledgePoint.id;
      references 为 AI 沉淀的参考链接 [{url, note}](可缺失, commit 时规范化为
      KnowledgePoint.reference_links)。
    - generation_status: 大纲生成状态 idle / generating / revising / completed / failed
      (与生命周期 status 分列, 前端轮询看这个字段)
    - revision: 大纲修订计数(骨架每次被接受写入时 +1; 后台任务持旧 revision
      检测到不一致时放弃写入, 防止陈旧覆盖)
    - daily_minutes: 每日学习分钟数(时长卡片选择后写入)
    - preferences_json: 目标级学习偏好 {style_tags, style_note, general_notes}
    - preferences_acknowledged: 是否已完成一次性偏好询问(绝不问第二次)
    - ai_notes_json: 引导 AI 记录的目标级备注(字符串列表, 用户不可见)。
      与偏好同管道贯穿下游: 注入骨架/章节 KP/修订生成 prompt, commit 时并入
      learning_preferences 供出题/对答如流/轻松一课消费。写入通道: 聊天轮的
      set_ai_notes 工具 + 固定检查点(生成前/提交前/修订前)的 run_memo_round;
      整表覆盖式策展, 换题(set_title reset)时清空
    - committed_outline_id: commit 后生成的 Outline id(无外键, 目标可能先被删除)
    """

    __tablename__ = "guided_outline_drafts"

    ai_trace_key: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), default=uuid4, server_default=func.gen_random_uuid()
    )

    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id"),
        nullable=False,
        index=True,
        comment="用户 ID",
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="active",
        server_default="active",
        comment="草稿状态: active(进行中) / committed(已提交) / abandoned(已放弃)",
    )
    domain: Mapped[str | None] = mapped_column(
        String(128),
        nullable=True,
        comment="学习主题(set_title 工具校验通过后写入)",
    )
    depth_type: Mapped[str | None] = mapped_column(
        String(32),
        nullable=True,
        comment="已选深度类型(卡片选择后写入)",
    )
    recommended_depth: Mapped[str | None] = mapped_column(
        String(32),
        nullable=True,
        comment="AI 推荐的深度档位(渲染推荐角标)",
    )
    depth_options_json: Mapped[list | None] = mapped_column(
        JSON,
        nullable=True,
        comment="五档深度选项缓存(复用自由输入序列化格式)",
    )
    depth_options_status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="none",
        server_default="none",
        comment="深度选项状态: none / generating / ready / failed",
    )
    chapters_json: Mapped[list | None] = mapped_column(
        JSON,
        nullable=True,
        comment="章节草稿 JSON(内联知识点与每章生成状态, 形状见类 docstring)",
    )
    generation_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="idle",
        server_default="idle",
        comment="大纲生成状态: idle / awaiting_confirmation / generating / revising / completed / failed",
    )
    revision: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="大纲修订计数(骨架被接受写入时 +1, 后台写入者以此防陈旧覆盖)",
    )
    daily_minutes: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        comment="每日学习分钟数(时长卡片选择后写入)",
    )
    initial_question_count: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="用户确认的首次学习题数; NULL 表示尚未确认"
    )
    preferences_json: Mapped[dict | None] = mapped_column(
        JSON,
        nullable=True,
        comment="目标级学习偏好: {style_tags, style_note, general_notes}",
    )
    preferences_acknowledged: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
        comment="是否已完成一次性偏好询问(绝不问第二次)",
    )
    ai_notes_json: Mapped[list | None] = mapped_column(
        JSON,
        nullable=True,
        comment="引导 AI 记录的目标级备注(用户不可见, 随 commit 并入 learning_preferences)",
    )
    learning_mode: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="question_first",
        server_default="question_first",
        comment="学习模式: question_first(先练后学) / knowledge_first(先学后练), commit 时复制到 Outline",
    )
    committed_outline_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        nullable=True,
        comment="commit 后生成的 Outline ID(无外键, 目标可能先被删除)",
    )

    __table_args__ = (
        Index(
            "uq_guided_drafts_active_user",
            "user_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
    )


class GuidedDraftFile(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """引导式创建会话中上传的文件素材(单文件一行, 独立状态机)。

    生命周期: 上传落库(parsing) -> 文本提取 -> AI 消化(digesting) -> ready/failed。
    提取文本与消化摘要(digest)始终保留在行内; 原始文件对象在 commit 时清除
    (original_purged), 行本身脱离草稿(draft_id 置空)挂到物化后的 Outline 上
    (outline_id), 与 Outline 同生命周期供下游按需消费。

    字段说明:
    - draft_id: 所属引导草稿(级联删除); commit 后为 NULL(素材已随目标物化)
    - outline_id: commit 后关联的学习目标(级联删除, 目标删除时素材行一并删除)
    - user_id: 归属用户(账号注销兜底清理用)
    - filename: 原始文件名(展示用, 超长截断)
    - file_type: pdf / docx / xlsx / txt
    - size_bytes: 原始文件字节数
    - storage_key: 原始文件对象 key(清除后置 NULL)
    - status: parsing(提取中) / digesting(消化中) / ready(已理解) / failed(失败)
    - error_message: 失败原因(用户可读中文)
    - attempts: 处理尝试次数(手动重试递增)
    - extracted_text: 提取的正文文本(截断上限内), 供 Agent 工具按需读取
    - char_count: 提取文本字符数
    - truncated: 提取是否因超上限被截断
    - sections_json: 分节索引 [{index, label, start, end}](read_file_section 路由表)
    - digest: 消化摘要(markdown, 用户可读 = 实际注入生成 prompt 的同一份产物)
    - digest_summary: 一句话预览(卡片行/确认卡/下游 file_notes 用)
    - user_note: 用户对这份素材的补充说明(镜像知识点期望, 注入生成 prompt)
    - sha256: 原始文件哈希(安全审计/未来黑名单用, 上传时计算)
    - original_purged: 原始文件对象是否已清除(commit 后即清, 提取文本保留)
    """

    __tablename__ = "guided_draft_files"
    __table_args__ = (
        CheckConstraint(
            "num_nonnulls(draft_id, outline_id, edit_id, card_conversation_id, dispute_id, lesson_conversation_id) = 1",
            name="ck_attachment_owner",
        ),
    )

    edit_id: Mapped[UUID | None] = mapped_column(ForeignKey("outline_edits.id", ondelete="CASCADE"), index=True)
    card_conversation_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("card_chat_conversations.id", ondelete="CASCADE"), index=True
    )
    dispute_id: Mapped[UUID | None] = mapped_column(ForeignKey("disputes.id", ondelete="CASCADE"), index=True)
    lesson_conversation_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("lesson_chat_conversations.id", ondelete="CASCADE"), index=True
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    draft_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("guided_outline_drafts.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
        comment="所属引导草稿 ID(commit 后置 NULL)",
    )
    outline_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("outlines.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
        comment="commit 后关联的学习目标 ID(与目标同生命周期)",
    )
    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id"),
        nullable=False,
        index=True,
        comment="用户 ID",
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False, comment="原始文件名(展示用)")
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    file_type: Mapped[str] = mapped_column(String(16), nullable=False, comment="文件类型: pdf/docx/xlsx/txt")
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="原始文件字节数")
    storage_key: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="原始文件对象 key(清除后置 NULL)"
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="parsing",
        server_default="parsing",
        comment="状态: parsing / digesting / ready / failed",
    )
    error_message: Mapped[str | None] = mapped_column(String(500), nullable=True, comment="失败原因(用户可读)")
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="处理尝试次数"
    )
    extracted_text: Mapped[str | None] = mapped_column(Text, nullable=True, comment="提取的正文文本(截断上限内)")
    char_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="提取文本字符数")
    truncated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false(), comment="提取是否被截断"
    )
    sections_json: Mapped[list | None] = mapped_column(
        JSON, nullable=True, comment="分节索引 [{index, label, start, end}]"
    )
    digest: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="消化摘要(markdown, 用户可读=实际注入的同一份)"
    )
    digest_summary: Mapped[str | None] = mapped_column(String(300), nullable=True, comment="一句话预览")
    user_note: Mapped[str | None] = mapped_column(String(200), nullable=True, comment="用户对素材的补充说明")
    sha256: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="原始文件 SHA256(安全审计/未来黑名单用)"
    )
    original_purged: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
        comment="原始文件对象是否已清除(commit 后即清, 提取文本保留)",
    )


class GuidedOutlineMessage(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """引导式创建对话的单条消息。

    字段说明:
    - draft_id: 所属草稿(草稿删除时级联删除)
    - role: user / ai
    - content: 消息文本
    - meta: 卡片标记 {"card": "depth_pick"|"outline"|"time_pick"|"confirm"},
      普通消息为 NULL; 卡片内容永远渲染自草稿当前状态, meta 只决定锚点位置
    - seq: 草稿内消息序号(从 1 递增, 保证时间线排序稳定, 避免同刻并列)
    """

    __tablename__ = "guided_outline_messages"

    draft_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("guided_outline_drafts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="所属引导草稿 ID",
    )
    role: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        comment="角色: user / ai",
    )
    content: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        comment="消息文本",
    )
    meta: Mapped[dict | None] = mapped_column(
        JSON,
        nullable=True,
        comment='卡片标记: {"card": "depth_pick|outline|time_pick|confirm"}, 普通消息为 NULL',
    )
    seq: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        comment="草稿内消息序号(从 1 递增)",
    )


class PendingStorageDeletion(Base):
    """附件及资料原件共用存储前缀；任务独立于会被级联删除的业务行。"""

    __tablename__ = "pending_storage_deletions"

    storage_key: Mapped[str] = mapped_column(Text, primary_key=True)
    attachment_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    retry_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
