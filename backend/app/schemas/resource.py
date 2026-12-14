"""Discovery only plans queries; collected articles and videos are never sent back to AI."""

from datetime import datetime
from uuid import UUID

from pydantic import AliasChoices, BaseModel, Field, field_validator, model_validator


class ResourcePlan(BaseModel):
    outline_id: UUID
    topic: str = Field(min_length=1, max_length=150)
    zhihu_query: str = Field(min_length=1, max_length=150, validation_alias=AliasChoices("zhihu_query", "wechat_query"))
    web_query: str = Field(min_length=1, max_length=150, validation_alias=AliasChoices("web_query", "bilibili_query"))

    @field_validator("zhihu_query", "web_query")
    @classmethod
    def valid_query(cls, value: str) -> str:
        value = value.strip()
        if not value or any(ord(char) < 32 for char in value):
            raise ValueError("搜索词不能为空或包含控制字符")
        return value


class ResourcePlanDecision(BaseModel):
    plan: ResourcePlan | None
    skip_reason: str = Field(default="", max_length=300)

    @model_validator(mode="after")
    def explain_skip(self):
        if self.plan is None and not self.skip_reason.strip():
            raise ValueError("跳过查询时必须说明原因")
        return self


class ResourceItemResponse(BaseModel):
    id: UUID
    source: str
    title: str
    publisher: str
    url: str
    cover_available: bool
    cover_version: str | None
    icon_available: bool = False
    site_name: str = ""
    site_host: str = ""
    content_at: datetime | None = None


class ResourceFeedResponse(BaseModel):
    items: list[ResourceItemResponse]
    next_cursor: str | None
    has_goals: bool
    collecting: bool
