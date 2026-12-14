"""课程级持久答疑；按知识点保存滚动摘要，避免跨知识点污染。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class LessonChatConversation(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "lesson_chat_conversations"

    lesson_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("easy_lessons.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    next_seq: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    summary_status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    summary_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    summary_upto_seq: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class LessonChatMessage(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "lesson_chat_messages"
    __table_args__ = (
        UniqueConstraint("conversation_id", "seq", name="uq_lesson_chat_seq"),
        UniqueConstraint("conversation_id", "request_id", name="uq_lesson_chat_request"),
    )

    conversation_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("lesson_chat_conversations.id", ondelete="CASCADE"), index=True
    )
    seq: Mapped[int] = mapped_column(Integer)
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)
    attachment_ids: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    request_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    position_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    quote: Mapped[str | None] = mapped_column(Text, nullable=True)
    kp_ids: Mapped[list] = mapped_column(JSON, default=list)


class LessonChatSummary(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "lesson_chat_summaries"
    __table_args__ = (UniqueConstraint("conversation_id", "kp_id", name="uq_lesson_chat_summary_kp"),)

    conversation_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("lesson_chat_conversations.id", ondelete="CASCADE"), index=True
    )
    kp_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("knowledge_points.id", ondelete="CASCADE"), index=True
    )
    summary: Mapped[str] = mapped_column(Text)
    summary_generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
