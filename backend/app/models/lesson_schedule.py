"""每日课堂规则与每日执行实例。"""

from datetime import date, datetime
from uuid import UUID

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class LessonSchedule(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    presentation_mode: Mapped[str] = mapped_column(String(16), default="audio", server_default="audio")

    __tablename__ = "lesson_schedules"
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    outline_id: Mapped[UUID] = mapped_column(ForeignKey("outlines.id", ondelete="CASCADE"), unique=True)
    local_time: Mapped[str] = mapped_column(String(5))
    timezone: Mapped[str] = mapped_column(String(64))
    duration_minutes: Mapped[int] = mapped_column(Integer, default=15)
    requirements: Mapped[str] = mapped_column(String(100), default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    next_scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_result: Mapped[str | None] = mapped_column(String(100), nullable=True)


class LessonScheduleRun(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "lesson_schedule_runs"
    __table_args__ = (UniqueConstraint("schedule_id", "local_date"),)
    schedule_id: Mapped[UUID] = mapped_column(ForeignKey("lesson_schedules.id", ondelete="CASCADE"), index=True)
    local_date: Mapped[date] = mapped_column(Date)
    reservation_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("lesson_reservations.id", ondelete="SET NULL"), nullable=True
    )
    result: Mapped[str] = mapped_column(String(100))
