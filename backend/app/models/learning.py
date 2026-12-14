"""学习事件与记忆状态。原始事实、当前模型和实际排期分别存储。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, ForeignKey, Identity, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class KpAssessmentSpec(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "kp_assessment_specs"
    __table_args__ = (UniqueConstraint("kp_id", "version"),)

    kp_id: Mapped[UUID] = mapped_column(ForeignKey("knowledge_points.id", ondelete="CASCADE"), index=True)
    version: Mapped[str] = mapped_column(String(64))
    content: Mapped[dict] = mapped_column(JSON)


class QuestionAttempt(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "question_attempts"

    delivery_sequence: Mapped[int] = mapped_column(BigInteger, Identity(), unique=True)
    __table_args__ = (UniqueConstraint("session_id", "question_id"),)

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kp_id: Mapped[UUID] = mapped_column(ForeignKey("knowledge_points.id", ondelete="CASCADE"), index=True)
    session_id: Mapped[UUID] = mapped_column(ForeignKey("sessions.id", ondelete="CASCADE"))
    question_id: Mapped[UUID] = mapped_column(ForeignKey("questions.id", ondelete="CASCADE"))
    delivered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 未确认呈现过程时不能自动视为无辅助测验。
    assistance_observed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    assisted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class KpMemoryState(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "kp_memory_states"
    __table_args__ = (UniqueConstraint("user_id", "kp_id"),)

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kp_id: Mapped[UUID] = mapped_column(ForeignKey("knowledge_points.id", ondelete="CASCADE"), index=True)
    spec_version: Mapped[str] = mapped_column(String(64))
    algorithm_version: Mapped[str] = mapped_column(String(32))
    # 按考点 id 存储 FSRS 卡片; 不同考点的记忆分别更新。
    card: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    stage: Mapped[str] = mapped_column(String(32), default="learning")
    needs_verification: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    last_exposure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class KpLearningEvent(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "kp_learning_events"
    __table_args__ = (UniqueConstraint("user_id", "kp_id", "source_key"),)

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kp_id: Mapped[UUID] = mapped_column(ForeignKey("knowledge_points.id", ondelete="CASCADE"), index=True)
    source_key: Mapped[str] = mapped_column(String(160))
    kind: Mapped[str] = mapped_column(String(32))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    payload: Mapped[dict] = mapped_column(JSON)
