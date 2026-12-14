"""Public attachment contracts shared by all text conversations."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.guided_outline import GuidedDraftFileResponse, GuidedFileSectionResponse


class AttachmentResponse(GuidedDraftFileResponse):
    status: Literal["parsing", "digesting", "ready", "failed", "deleted"]
    read_only: bool = False
    source_url: str | None = None


class AttachmentDetailResponse(AttachmentResponse):
    digest: str | None = None
    sections: list[GuidedFileSectionResponse] = Field(default_factory=list)


class AttachmentNotifyRequest(BaseModel):
    position_seconds: float | None = Field(default=None, ge=0, le=86400, allow_inf_nan=False)
    batch_id: UUID
    file_ids: list[UUID] = Field(min_length=1, max_length=10)


class AttachmentNoteRequest(BaseModel):
    note: str = Field(max_length=200)


class AttachmentNotifyResponse(BaseModel):
    files: list[AttachmentResponse]
    conversation: dict
