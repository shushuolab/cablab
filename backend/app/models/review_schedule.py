"""ReviewSchedule（复习排期）模型。

基于艾宾浩斯遗忘曲线为每个知识点生成复习计划，
控制知识点在何时重新出现以供复习。
"""

from datetime import date, datetime
from uuid import UUID

from sqlalchemy import Date, DateTime, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class ReviewSchedule(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """复习排期。

    字段说明：
    - outline_id: 所属大纲 ID
    - kp_id: 关联的知识点 ID
    - user_id: 用户 ID
    - next_review_at: 下次复习时间
    - interval_days: 本次复习间隔天数
    - completed_count: 已完成复习次数（用于决定下一次间隔）
    - status: 排期状态（pending / completed / skipped）
    """

    __tablename__ = "review_schedules"

    memory_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    outline_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("outlines.id"),
        nullable=False,
        index=True,
        comment="所属学习大纲 ID",
    )
    kp_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("knowledge_points.id"),
        nullable=False,
        index=True,
        comment="关联的知识点 ID",
    )
    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id"),
        nullable=False,
        index=True,
        comment="用户 ID",
    )
    next_review_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        comment="下次应复习时间",
    )
    interval_days: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        comment="本次复习间隔天数",
    )
    completed_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        comment="已完成复习次数（决定下一次间隔档位）",
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="pending",
        comment="排期状态：pending（待复习）、completed（已完成）、skipped（已跳过）",
    )
    last_counted_date: Mapped[date | None] = mapped_column(
        Date,
        nullable=True,
        comment="最近一次计入升档的本地日期 — 同日升档守卫: 同一 (user, kp) 每个本地日最多升档一次",
    )
