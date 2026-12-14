"""目标知识点编辑草稿，与正式目标隔离。"""

from uuid import UUID

from sqlalchemy import JSON, ForeignKey, Integer
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class OutlineEdit(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "outline_edits"
    outline_id: Mapped[UUID] = mapped_column(ForeignKey("outlines.id", ondelete="CASCADE"), unique=True)
    base_revision: Mapped[int] = mapped_column(Integer, default=0)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    chapters: Mapped[list] = mapped_column(JSON, default=list)
    messages: Mapped[list] = mapped_column(JSON, default=list)
    history: Mapped[list] = mapped_column(JSON, default=list)
