"""Durable discovery plans and the user's permanent, unified resource feed."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class ResourceCollection(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "resource_collections"
    __table_args__ = (Index("ix_resource_collections_pending", "status", "next_attempt_at"),)

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    outline_id: Mapped[UUID | None] = mapped_column(ForeignKey("outlines.id", ondelete="SET NULL"))
    outline_revision: Mapped[int | None] = mapped_column(Integer)
    business_key: Mapped[str] = mapped_column(String(160), unique=True)
    trigger: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(20), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    lease_token: Mapped[UUID | None]
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    context_hash: Mapped[str | None] = mapped_column(String(64))
    context: Mapped[dict | None] = mapped_column(JSON)
    plan: Mapped[dict | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(String(500))


class ResourceSearch(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "resource_searches"
    __table_args__ = (UniqueConstraint("collection_id", "source", name="uq_resource_search_source"),)

    collection_id: Mapped[UUID] = mapped_column(ForeignKey("resource_collections.id", ondelete="CASCADE"), index=True)
    source: Mapped[str] = mapped_column(String(16))
    query: Mapped[str] = mapped_column(String(150))
    task_id: Mapped[UUID | None] = mapped_column(ForeignKey("background_jobs.id", ondelete="SET NULL"), unique=True)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)


class ResourceItem(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "resource_items"
    __table_args__ = (
        UniqueConstraint("user_id", "identity", name="uq_resource_item_user_identity"),
        Index("ix_resource_items_feed", "user_id", "published_at", "position", "id"),
    )

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    collection_id: Mapped[UUID | None] = mapped_column(ForeignKey("resource_collections.id", ondelete="SET NULL"))
    identity: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(Text)
    publisher: Mapped[str] = mapped_column(String(200))
    source_metadata: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    url: Mapped[str] = mapped_column(Text)
    cover_key: Mapped[str | None] = mapped_column(String(200))
    cover_hash: Mapped[str | None] = mapped_column(String(64))
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    position: Mapped[int] = mapped_column(Integer)


class ResourceSiteIcon(TimestampMixin, Base):
    __tablename__ = "resource_site_icons"

    host: Mapped[str] = mapped_column(String(253), primary_key=True)
    storage_key: Mapped[str | None] = mapped_column(String(200))
    sha256: Mapped[str | None] = mapped_column(String(64))
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
