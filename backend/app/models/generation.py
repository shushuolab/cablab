"""已接受的生成请求。幂等键、调用记录与交付结果一起持久化。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import JSON, Boolean, CheckConstraint, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.clock import now
from app.models.base import Base, UUIDPrimaryKeyMixin


class GenerationOperation(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "generation_operations"

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    request_key: Mapped[str] = mapped_column(String(180))
    feature: Mapped[str] = mapped_column(String(48))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    provider_calls: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    status: Mapped[str] = mapped_column(String(16), default="reserved")
    context_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("user_id", "request_key", name="uq_generation_request_key"),
        CheckConstraint("status IN ('reserved', 'settled', 'released')", name="ck_generation_status"),
    )
