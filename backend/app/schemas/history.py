"""History 模块的 Pydantic 请求与响应模型。

包含答题历史查询相关的数据结构。
"""

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.question import Answer


class HistorySortBy(StrEnum):
    """答题历史的排序方式。"""

    answered_at = "answered_at"
    mastery_score = "mastery_score"


class HistoryFilter(BaseModel):
    """答题历史列表的查询过滤条件。"""

    outline_id: UUID | None = None
    kp_id: UUID | None = None
    question_type: str | None = None
    verdict: str | None = None
    sort_by: HistorySortBy = HistorySortBy.answered_at
    sort_desc: bool = True
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=20, ge=1, le=100)


class DisputeMessageBrief(BaseModel):
    """争议对话消息的简要信息。"""

    role: str
    content: str


class HistoryItem(BaseModel):
    """单条答题历史记录。"""

    response_id: UUID
    question_id: UUID
    kp_id: UUID
    kp_title: str
    outline_id: UUID
    outline_domain: str
    question_type: str
    question_content: dict
    user_answer: Answer | None
    standard_answer: Answer
    final_verdict: str
    mastery_score: float | None = None
    learning_result: dict | None = None
    ai_grading: dict | None = None
    is_give_up: bool
    is_bookmarked: bool
    answered_at: datetime
    dispute_messages: list[DisputeMessageBrief] = Field(default_factory=list)


class HistoryListResponse(BaseModel):
    """答题历史列表响应体。"""

    items: list[HistoryItem]
    total: int
    offset: int
    limit: int
