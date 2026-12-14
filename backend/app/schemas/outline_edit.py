"""知识点编辑接口与工具参数。"""

import json
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema

from app.schemas.guided_outline import GuidedPreferencesRequest


class SaveKnowledgePoint(BaseModel):
    """新增时提供完整内容; 更新时省略的字段保留原值。"""

    model_config = ConfigDict(extra="forbid")
    id: UUID | None = None
    chapter_index: int | SkipJsonSchema[None] = Field(default=None, ge=0)
    order_index: int | SkipJsonSchema[None] = Field(default=None, ge=0)
    title: str | SkipJsonSchema[None] = Field(default=None, min_length=1, max_length=256)
    description: str | SkipJsonSchema[None] = Field(default=None, min_length=1, max_length=5000)
    core_concepts: list[str] | SkipJsonSchema[None] = Field(default=None, min_length=1, max_length=5)
    key_terms: Annotated[list[str], Field(min_length=1, max_length=20)] | SkipJsonSchema[None] = None
    common_misconceptions: Annotated[list[str], Field(min_length=1, max_length=20)] | SkipJsonSchema[None] = None
    replace_content: bool = False

    @field_validator(
        "chapter_index",
        "order_index",
        "title",
        "description",
        "core_concepts",
        "key_terms",
        "common_misconceptions",
        mode="before",
    )
    @classmethod
    def reject_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("不能传入 null; 不修改时请省略字段")
        return value

    @field_validator("title", "description", mode="before")
    @classmethod
    def trim_text(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("core_concepts", "key_terms", "common_misconceptions", mode="before")
    @classmethod
    def decode_concepts(cls, value: object) -> object:
        # 部分兼容端点将数组工具参数二次 JSON 编码; 解码后仍执行完整的列表校验。
        return json.loads(value) if isinstance(value, str) else value

    @field_validator("core_concepts", "key_terms", "common_misconceptions")
    @classmethod
    def valid_concepts(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return value
        concepts = [item.strip() for item in value]
        if any(not item or len(item) > 256 for item in concepts) or len(set(concepts)) != len(concepts):
            raise ValueError("概念、术语和常见误区应为不重复的简短文本")
        return concepts

    @model_validator(mode="after")
    def valid_fields(self) -> "SaveKnowledgePoint":
        for key in ("chapter_index", "order_index", "title", "description", "core_concepts"):
            if key in self.model_fields_set and getattr(self, key) is None:
                raise ValueError(f"{key} 不能为 null; 不修改时请省略")
        if self.id is None and self.chapter_index is None:
            raise ValueError("新增知识点需提供章节")
        if self.id is None or self.replace_content:
            self.require_complete_content()
        return self

    def require_complete_content(self) -> None:
        required = ("title", "description", "core_concepts", "key_terms", "common_misconceptions")
        missing = [key for key in required if getattr(self, key) is None]
        if missing:
            raise ValueError(
                f"新增或实质更换内容需提供标题、描述、核心概念、关键词和常见误区；缺少：{', '.join(missing)}"
            )


class SaveKnowledgePointTool(SaveKnowledgePoint):
    """模型使用与界面一致的编号；仅在工具执行边界转换内部索引。"""

    chapter_index: Annotated[int, Field(ge=1)] | SkipJsonSchema[None] = Field(
        default=None, alias="chapter_number", description="章节编号，从 1 开始，与用户看到的第几章一致"
    )
    order_index: Annotated[int, Field(ge=1)] | SkipJsonSchema[None] = Field(
        default=None, alias="position", description="知识点在目标章节中的最终位置，从 1 开始"
    )

    def to_internal(self) -> SaveKnowledgePoint:
        values = self.model_dump(exclude_unset=True)
        for key in ("chapter_index", "order_index"):
            if key in values:
                values[key] -= 1
        return SaveKnowledgePoint.model_validate(values)


class DeleteKnowledgePoints(BaseModel):
    model_config = ConfigDict(extra="forbid")
    knowledge_point_ids: list[UUID] = Field(min_length=1, max_length=5000)


class EditChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    revision: int = Field(ge=0)
    request_id: UUID | None = None


class EditSettingsRequest(BaseModel):
    revision: int = Field(ge=0)
    daily_minutes: int | None = Field(default=None, ge=5, le=180)
    preferences: GuidedPreferencesRequest | None = None


class EditRetryRequest(BaseModel):
    message_id: UUID


class EditCommitRequest(BaseModel):
    revision: int = Field(ge=0)
    base_revision: int = Field(ge=0)


class RestoreKpRequest(BaseModel):
    kp_id: UUID
    revision: int = Field(ge=0)


class GoalPreferencesTool(GuidedPreferencesRequest):
    """完整覆盖可见偏好；模型必须显式提供每个字段，避免遗漏导致意外清空。"""

    model_config = ConfigDict(extra="forbid")
    style_tags: list[str] = Field(max_length=5)
    style_note: str | None = Field(max_length=200)
    general_notes: list[str] = Field(max_length=5)
