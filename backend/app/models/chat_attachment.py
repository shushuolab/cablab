"""Common attachment records, retaining the existing physical file table."""

from uuid import UUID

from sqlalchemy import JSON, ForeignKey, String
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.guided_outline import GuidedDraftFile

ChatAttachment = GuidedDraftFile


class AttachmentBatch(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "chat_attachment_batches"

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    scope: Mapped[str] = mapped_column(String(16))
    owner_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), index=True)
    file_ids: Mapped[list] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16), default="running")
