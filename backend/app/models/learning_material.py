"""Editable material workspaces and immutable versions used by learning."""

from uuid import UUID

from pgvector.sqlalchemy import Vector
from sqlalchemy import JSON, Boolean, CheckConstraint, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class MaterialWorkspace(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "material_workspaces"
    __table_args__ = (CheckConstraint("num_nonnulls(draft_id, outline_id) = 1", name="ck_material_workspace_owner"),)

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    draft_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("guided_outline_drafts.id", ondelete="CASCADE"), unique=True
    )
    outline_id: Mapped[UUID | None] = mapped_column(ForeignKey("outlines.id", ondelete="CASCADE"), unique=True)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    mode: Mapped[str] = mapped_column(String(16), default="topic")
    published_mode: Mapped[str] = mapped_column(String(16), default="topic")
    dirty: Mapped[bool] = mapped_column(Boolean, default=False)
    reviewed_revision: Mapped[int | None] = mapped_column(Integer)


class LearningMaterial(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "learning_materials"
    __table_args__ = (UniqueConstraint("workspace_id", "attachment_id", name="uq_material_attachment"),)

    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("material_workspaces.id", ondelete="CASCADE"), index=True)
    attachment_id: Mapped[UUID | None] = mapped_column(ForeignKey("guided_draft_files.id", ondelete="SET NULL"))
    title: Mapped[str] = mapped_column(String(255))
    file_type: Mapped[str] = mapped_column(String(16))
    source_url: Mapped[str | None] = mapped_column(Text)
    storage_key: Mapped[str | None] = mapped_column(Text)
    source_hash: Mapped[str | None] = mapped_column(String(64))
    # Source segments are immutable after extraction; normal learning never parses the binary.
    source_json: Mapped[list | None] = mapped_column(JSON)
    blocks_json: Mapped[list] = mapped_column(JSON, default=list)
    proposals_json: Mapped[list] = mapped_column(JSON, default=list)
    role: Mapped[str] = mapped_column(String(16), default="reference")
    selected: Mapped[bool] = mapped_column(Boolean, default=True)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    published_revision: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(24), default="queued")
    stage: Mapped[str] = mapped_column(String(24), default="extracting")
    completed_units: Mapped[int] = mapped_column(Integer, default=0)
    total_units: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str | None] = mapped_column(String(500))
    task_id: Mapped[UUID | None] = mapped_column(ForeignKey("background_jobs.id", ondelete="SET NULL"))
    generation: Mapped[int] = mapped_column(Integer, default=0)


class MaterialVersion(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "material_versions"
    __table_args__ = (UniqueConstraint("material_id", "revision", name="uq_material_version"),)

    material_id: Mapped[UUID] = mapped_column(ForeignKey("learning_materials.id", ondelete="CASCADE"), index=True)
    revision: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16))
    selected: Mapped[bool] = mapped_column(Boolean)
    source_hash: Mapped[str | None] = mapped_column(String(64))
    blocks_json: Mapped[list] = mapped_column(JSON)


class MaterialEditTurn(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "material_edit_turns"

    material_id: Mapped[UUID] = mapped_column(ForeignKey("learning_materials.id", ondelete="CASCADE"), index=True)
    base_revision: Mapped[int] = mapped_column(Integer)
    suggestion_revision: Mapped[int | None] = mapped_column(Integer)
    user_message: Mapped[str] = mapped_column(Text)
    assistant_message: Mapped[str | None] = mapped_column(Text)
    suggested_blocks: Mapped[list | None] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(20), default="generating")


class MaterialEmbedding(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "material_embeddings"
    __table_args__ = (UniqueConstraint("user_id", "model_key", "content_hash", name="uq_material_embedding"),)

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    model_key: Mapped[str] = mapped_column(String(64))
    content_hash: Mapped[str] = mapped_column(String(64))
    embedding: Mapped[list] = mapped_column(Vector(2048))


class MaterialEvidenceIssue(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "material_evidence_issues"
    __table_args__ = (UniqueConstraint("kp_id", "context_token", "target_title", name="uq_material_evidence_issue"),)

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kp_id: Mapped[UUID] = mapped_column(ForeignKey("knowledge_points.id", ondelete="CASCADE"), index=True)
    context_token: Mapped[str] = mapped_column(String(24))
    target_title: Mapped[str] = mapped_column(String(240))
    message: Mapped[str] = mapped_column(Text)
