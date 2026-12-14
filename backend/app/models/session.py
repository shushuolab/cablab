"""Session（学习会话）模型。

一次具体的学习过程，包含按优先级排序的知识点队列（kp_queue）
及当前答题进度（current_index）。
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, String, Text, func, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class Session(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """学习会话。

    字段说明：
    - plan_id: 关联的学习计划 ID
    - user_id: 用户 ID
    - started_at: 会话开始时间
    - ended_at: 会话结束时间（完成时填充）
    - completed_count: 已完成答题数量
    - status: 会话状态（in_progress / completed / expired）
    - type: 会话类型（normal / practice / error_review）
    - kp_queue: 知识点 ID 队列（JSON 列表），按优先级排序
    - current_index: 当前答题索引（指向 kp_queue 中的位置）
    """

    __tablename__ = "sessions"
    __table_args__ = (
        Index(
            "ix_sessions_summary_recovery",
            "updated_at",
            "id",
            postgresql_where=text("status = 'completed' AND summary_status IN ('pending', 'generating')"),
        ),
    )

    pre_generation_target_index: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # 队列位置 -> 最后交付的题目 ID。浏览、换题和作答进度分别维护。
    question_slots: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    plan_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("plans.id"),
        nullable=True,
        index=True,
        comment="关联的学习计划 ID（review 清欠会话为 NULL：跨目标、不属于任何计划）",
    )
    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id"),
        nullable=False,
        index=True,
        comment="用户 ID",
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        comment="会话开始时间",
    )
    ended_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="会话结束时间（完成时填充）",
    )
    completed_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        comment="已完成答题数量",
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="in_progress",
        comment="会话状态：in_progress（进行中）、completed（已完成）、expired（已过期）",
    )
    type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="normal",
        comment="会话类型：normal（日常学习）、practice（专项练习）、error_review（错题复习）、review（清欠复习：跨目标清偿逾期复习债）",
    )
    kp_queue: Mapped[list] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        comment="知识点 ID 队列（JSON 列表），按 5 级优先级排序",
    )
    current_index: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        comment="当前答题索引，指向 kp_queue 中的位置",
    )
    current_question_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("questions.id"),
        nullable=True,
        comment="当前正在展示的题目 ID，用于离开后返回时复用",
    )
    pre_generated_question_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("questions.id"),
        nullable=True,
        comment="后台预生成的下一题题目 ID",
    )
    pre_generation_status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="idle",
        comment="预生成状态：idle、pending、completed、failed",
    )
    pre_generation_target_kp_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        nullable=True,
        comment="后台预生成任务对应的知识点 ID",
    )
    pre_generation_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="后台预生成任务开始时间",
    )
    summary_status: Mapped[str | None] = mapped_column(
        String(16),
        nullable=True,
        comment="AI 小结生成状态: pending/generating/ready/failed",
    )
    summary_content: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment="AI 小结正文(新版为 JSON 槽位字符串, 旧数据为 Markdown)",
    )
    summary_generated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="AI 小结生成完成时间",
    )
    question_delivered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="当前题目交付给前端的时间 — 服务端 engagement 计时起点",
    )
    budget_flexible_from: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        comment="时间预算柔性槽位起始下标: 之前的槽位为保底段(遗留+紧急复习), 不受预算停机影响; NULL=旧会话, 整队视为柔性",
    )
