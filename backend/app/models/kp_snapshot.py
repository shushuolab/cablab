"""知识点学习快照(KP Learning Snapshot)模型。

每个 (user, kp) 组合维护一条滚动更新的 AI 摘要快照: 定时任务把新增沉淀
(答题记录 / 对答如流摘要 / 轻松一课摘要 / 问一问摘要)合并进旧快照, 使快照
始终是该知识点学习情况的唯一浓缩记录, 注入出题/对答如流/问一问/轻松一课
的 system prompt。合并采用按来源的增量水位线, 材料超限时只推进到最后一条
被准入的记录, 剩余部分下个 tick 继续合并。
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class KpLearningSnapshot(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """单个用户在单个知识点上的滚动学习快照。

    字段说明:
    - user_id / kp_id: 归属, 联合唯一 (kp 删除时级联删除)
    - summary: 滚动快照正文 (AI 合并生成)
    - summary_status: 合并状态 pending / generating / ready / failed / skipped
    - summary_attempts: 合并尝试次数 (含失败, 用于限制重试; 新沉淀标脏时重置)
    - merge_pending: 脏标 — 有未合并的新沉淀 (claim 时清除, 合并期间新事件会重新置位)
    - question_requirements: AI 整合后的滚动出题要求列表 [str] — 来自历次
      问一问提取 (disputes.question_requirements), 合并时同义合并/新覆盖旧/
      撤回删除, 注入出题 prompt; NULL = 无
    - merged_*_until: 四个来源的增量水位线 (NULL = 从头合并)
      - 答题按 Response.answered_at
      - 三类单项摘要按各自的 summary_generated_at (与 ready 状态单调)

    updated_at (TimestampMixin) 即最近一次合并尝试时间。
    """

    __tablename__ = "kp_learning_snapshots"
    __table_args__ = (
        UniqueConstraint("user_id", "kp_id", name="uq_kp_snapshot_user_kp"),
        Index("ix_kp_snapshot_claim", "merge_pending", "summary_status"),
    )

    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id"),
        nullable=False,
        index=True,
        comment="用户 ID",
    )
    kp_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("knowledge_points.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="知识点 ID",
    )
    summary: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment="AI 滚动合并生成的学习快照正文",
    )
    summary_status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="pending",
        server_default="pending",
        comment="快照合并状态: pending / generating / ready / failed / skipped",
    )
    summary_attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="合并尝试次数(用于限制重试, 新沉淀标脏时重置)",
    )
    merge_pending: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        comment="是否有未合并的新沉淀(脏标)",
    )
    question_requirements: Mapped[list | None] = mapped_column(
        JSON,
        nullable=True,
        comment="AI 整合后的滚动出题要求列表 [str] (来自历次问一问提取, 上限 5 条); NULL = 无",
    )
    merged_response_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="答题记录合并水位线 (Response.answered_at)",
    )
    merged_voice_chat_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="对答如流摘要合并水位线 (VoiceChatSession.summary_generated_at)",
    )
    merged_lesson_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="轻松一课摘要合并水位线 (EasyLesson.summary_generated_at)",
    )
    merged_dispute_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="问一问摘要合并水位线 (Dispute.summary_generated_at)",
    )
    merged_card_chat_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="卡片对话摘要合并水位线 (CardChatConversation.summary_generated_at)",
    )

    merged_lesson_chat_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    merged_debate_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
