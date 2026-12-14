"""辩论会话、正式发言及按知识点归属的复盘材料。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class DebateSession(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "debate_sessions"
    __table_args__ = (UniqueConstraint("user_id", "request_id", name="uq_debate_create_request"),)

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    outline_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("outlines.id", ondelete="SET NULL"), nullable=True, index=True
    )
    request_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True))
    goal_name: Mapped[str] = mapped_column(String(128))
    custom_title: Mapped[str | None] = mapped_column(String(48), nullable=True)
    round_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    score_events: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(24), default="preparing")
    phase: Mapped[str] = mapped_column(String(24), default="designing")
    revision: Mapped[int] = mapped_column(Integer, default=0)
    user_side: Mapped[str | None] = mapped_column(String(8), nullable=True)
    user_mascot: Mapped[str] = mapped_column(String(16))
    opponent_mascot: Mapped[str] = mapped_column(String(16))
    opponent_level: Mapped[str] = mapped_column(String(16), default="standard", server_default="standard")
    topic: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    sources: Mapped[list] = mapped_column(JSON, default=list)
    # 兼容历史数据库；裁判已改为完整对局，不再读写论点账本。
    ledger: Mapped[list] = mapped_column(JSON, default=list)
    balance: Mapped[int] = mapped_column(Integer, default=0)
    match_point: Mapped[str | None] = mapped_column(String(8), nullable=True)
    winner: Mapped[str | None] = mapped_column(String(8), nullable=True)
    finish_reason: Mapped[str | None] = mapped_column(String(24), nullable=True)
    assists_used: Mapped[int] = mapped_column(Integer, default=0)
    pending_request: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    recap: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DebateMessage(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "debate_messages"
    __table_args__ = (
        UniqueConstraint("session_id", "sequence", name="uq_debate_message_sequence"),
        UniqueConstraint("session_id", "request_id", name="uq_debate_message_request"),
    )

    session_id: Mapped[UUID] = mapped_column(ForeignKey("debate_sessions.id", ondelete="CASCADE"), index=True)
    request_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True))
    sequence: Mapped[int] = mapped_column(Integer)
    side: Mapped[str] = mapped_column(String(8))
    origin: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)
    judgment: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class DebateSummary(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "debate_summaries"
    __table_args__ = (UniqueConstraint("session_id", "kp_id", name="uq_debate_summary_kp"),)

    session_id: Mapped[UUID] = mapped_column(ForeignKey("debate_sessions.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kp_id: Mapped[UUID] = mapped_column(ForeignKey("knowledge_points.id", ondelete="CASCADE"), index=True)
    summary: Mapped[str] = mapped_column(Text)
    summary_generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
