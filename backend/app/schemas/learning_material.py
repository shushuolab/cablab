"""Shared material wire and agent contracts. All edits are revision checked."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

MaterialMode = Literal["topic", "materials"]
MaterialRole = Literal["primary", "reference"]


class MaterialBlock(BaseModel):
    id: str = Field(min_length=1, max_length=100)
    kind: Literal["text", "table"] = "text"
    title: str = Field(default="", max_length=240)
    text: str = Field(default="", max_length=40_000)
    cells: list[list[str]] = Field(default_factory=list, max_length=200)
    formulas: dict[str, str] = Field(default_factory=dict)
    source_ids: list[str] = Field(default_factory=list, max_length=100)
    origin: str = Field(default="", max_length=500)
    kp_ids: list[UUID] = Field(default_factory=list, max_length=100)
    target_names: list[str] = Field(default_factory=list, max_length=5)
    status: Literal["ready", "needs_input", "excluded", "pending"] = "ready"
    issue: str | None = Field(default=None, max_length=1000)
    provenance: Literal["source", "user"] = "source"

    @model_validator(mode="after")
    def bounded_table(self):
        if any(len(row) > 100 or any(len(cell) > 4000 for cell in row) for row in self.cells):
            raise ValueError("表格列数或单元格内容超出限制")
        if len(self.formulas) > 20_000 or sum(len(s) for s in self.target_names) > 1200:
            raise ValueError("公式或考点内容过长")
        if self.status == "needs_input" and not self.issue:
            raise ValueError("待确认内容需要说明原因")
        return self


class MaterialSelection(BaseModel):
    attachment_id: UUID
    role: MaterialRole = "reference"


class MaterialAdoptRequest(BaseModel):
    revision: int = Field(ge=0)
    mode: MaterialMode = "topic"
    sources: list[MaterialSelection] = Field(min_length=1, max_length=10)
    replace_material_id: UUID | None = None


class MaterialEditRequest(BaseModel):
    revision: int = Field(ge=0)
    title: str | None = Field(default=None, min_length=1, max_length=255)
    role: MaterialRole | None = None
    selected: bool | None = None
    blocks: list[MaterialBlock] | None = Field(default=None, max_length=2000)


class MaterialChatRequest(BaseModel):
    revision: int = Field(ge=0)
    request_id: UUID | None = None
    message: str = Field(min_length=1, max_length=4000)
    block_ids: list[str] = Field(default_factory=list, max_length=100)


class MaterialModeRequest(BaseModel):
    revision: int = Field(ge=0)
    mode: MaterialMode


class MaterialRevisionRequest(BaseModel):
    revision: int = Field(ge=0)


class MaterialLinkRequest(BaseModel):
    url: str = Field(min_length=8, max_length=2048)


class BlockAnnotation(BaseModel):
    source_id: str
    title: str = Field(default="", max_length=240)
    kp_ids: list[UUID] = Field(default_factory=list, max_length=100)
    target_names: list[str] = Field(default_factory=list, max_length=5)
    issue: str | None = Field(default=None, max_length=1000)
    excluded_reason: str | None = Field(default=None, max_length=500)


class AnnotateBlocks(BaseModel):
    blocks: list[BlockAnnotation] = Field(min_length=1, max_length=100)


class MaterialProposal(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    description: str = Field(min_length=1, max_length=3000)
    core_concepts: list[str] = Field(min_length=1, max_length=5)
    key_terms: list[str] = Field(min_length=1, max_length=20)
    common_misconceptions: list[str] = Field(min_length=1, max_length=20)
    block_ids: list[str] = Field(min_length=1, max_length=100)
    chapter_number: int = Field(default=1, ge=1)


class MaterialProposals(BaseModel):
    points: list[MaterialProposal] = Field(default_factory=list, max_length=30)


class NormalizeMaterialChunk(BaseModel):
    blocks: list[BlockAnnotation] = Field(min_length=1, max_length=100)
    proposals: list[MaterialProposal] = Field(default_factory=list, max_length=10)


class AcceptMaterialProposals(BaseModel):
    revision: int = Field(ge=0)
    proposal_ids: list[str] = Field(min_length=1, max_length=30)


class MaterialTaskRequest(BaseModel):
    material_id: UUID
    generation: int = Field(ge=1)


class MaterialTaskResult(MaterialTaskRequest):
    complete: bool = True
