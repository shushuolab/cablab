"""RefreshToken model.

Stores user refresh tokens with rotation and revocation support.
Tokens are stored as SHA-256 hashes; plaintext never touches the database.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class RefreshToken(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Refresh token record.

    - user_id: token owner
    - token_hash: SHA-256 hash of the raw token (unique index for lookup)
    - expires_at: expiration time
    - revoked_at: revocation time (NULL = valid)
    - family_id: token family ID, shared across rotations from the same login
    - user_agent: optional client UA string
    """

    __tablename__ = "refresh_tokens"
    __table_args__ = (
        Index("ix_refresh_tokens_user_id", "user_id"),
        Index("ix_refresh_tokens_family_id", "family_id"),
    )

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        comment="Token owner user ID",
    )
    token_hash: Mapped[str] = mapped_column(
        String(64),
        unique=True,
        nullable=False,
        index=True,
        comment="SHA-256 hash of the raw token",
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        comment="Token expiration time",
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
        comment="Revocation time, NULL means valid",
    )
    family_id: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        index=True,
        comment="Token family ID for rotation grouping",
    )
    user_agent: Mapped[str | None] = mapped_column(
        String(512),
        nullable=True,
        default=None,
        comment="Client User-Agent",
    )
