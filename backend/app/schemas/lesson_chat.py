"""课程答疑接口与 AI 输出契约。"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class LessonChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    position_seconds: float = Field(default=0, ge=0, le=86400, allow_inf_nan=False)
    request_id: UUID

    @field_validator("message")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("请输入问题")
        return value.strip()


class LessonChatMessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    seq: int
    role: Literal["user", "ai"]
    content: str
    position_seconds: float | None = None
    quote: str | None = None
    attachment_ids: list[str] | None = None
    created_at: datetime


class LessonChatResponse(BaseModel):
    messages: list[LessonChatMessageResponse]


class LessonChatReply(BaseModel):
    response: str = Field(min_length=1, max_length=12000)
    kp_ids: list[UUID] = Field(max_length=10)


class LessonChatDigestItem(BaseModel):
    kp_id: UUID
    summary: str = Field(min_length=1, max_length=1500)


class LessonChatDigest(BaseModel):
    summaries: list[LessonChatDigestItem] = Field(max_length=10)
