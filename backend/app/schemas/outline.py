"""Outline 模块的 Pydantic 请求与响应模型。

包含大纲读取、生命周期与知识点管理等相关的数据结构。
创建统一走 AI 引导式(schemas/guided_outline.py), commit 时复用本模块的响应模型。
"""

import re
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.schemas.plan import PlanResponse

# --- Enums ---


class OutlineStatus(StrEnum):
    """大纲状态。"""

    active = "active"
    paused = "paused"
    archived = "archived"


class MasteryTag(StrEnum):
    """知识点掌握度标签。"""

    mastered = "mastered"
    partial = "partial"
    unknown = "unknown"


class ChapterGenerationStatus(StrEnum):
    """章节知识点生成状态。"""

    pending = "pending"
    processing = "processing"
    completed = "completed"
    failed = "failed"


# --- Response schemas ---

# AI freely generates depth tiers per topic; the slug is the option key.
# Semantic lowercase snake_case, <= 32 chars (matches the String(32) columns).
DEPTH_SLUG_PATTERN = r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$"


def _collapse_ws(value: Any) -> Any:
    """Collapse whitespace runs to a single space and strip (keeps text single-line)."""
    if isinstance(value, str):
        return re.sub(r"\s+", " ", value).strip()
    return value


class DepthOptionResponse(BaseModel):
    """深度选项的响应信息(档位由 AI 按主题自由生成, slug 为选项 key)。"""

    depth_type: str = Field(max_length=32, pattern=DEPTH_SLUG_PATTERN)
    label: str = Field(max_length=40)
    description: str = Field(max_length=400)
    estimated_duration: str = Field(max_length=40)

    @field_validator("depth_type", mode="before")
    @classmethod
    def _normalize_slug(cls, v: Any) -> Any:
        v = _collapse_ws(v)
        return v.lower() if isinstance(v, str) else v

    @field_validator("label", "description", "estimated_duration", mode="before")
    @classmethod
    def _normalize_text(cls, v: Any) -> Any:
        return _collapse_ws(v)


class QuestionContextResponse(BaseModel):
    """知识点的题目上下文信息。"""

    core_concepts: list[str] = []
    key_terms: list[str] = []
    common_misconceptions: list[str] = []


class KnowledgePointResponse(BaseModel):
    """知识点的完整响应信息。"""

    id: UUID
    chapter_index: int
    title: str
    description: str
    mastery_tag: MasteryTag
    question_context: QuestionContextResponse
    order_index: int
    has_answer_records: bool = False

    model_config = {"from_attributes": True}


class ChapterResponse(BaseModel):
    """大纲中的单个章节响应信息。"""

    title: str
    description: str
    children: list[UUID]


class ChapterGenerationStatusItem(BaseModel):
    """单个章节的知识点生成状态。"""

    chapter_index: int
    status: ChapterGenerationStatus
    error_message: str | None = None


class OutlineResponse(BaseModel):
    """大纲的完整响应信息。"""

    id: UUID
    user_id: UUID
    domain: str
    depth_type: str
    # Human-readable label of the chosen depth tier, resolved server-side from
    # the mirrored depth_options_json; None for legacy rows without the cache.
    depth_label: str | None = None
    chapters_json: list[ChapterResponse]
    status: OutlineStatus
    is_locked: bool
    learning_mode: str = "question_first"
    knowledge_points: list[KnowledgePointResponse] = []
    chapter_generation_status: list[ChapterGenerationStatusItem] = []
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class KnowledgePointStats(BaseModel):
    """知识点掌握度统计。"""

    total: int
    mastered: int
    partial: int
    unknown: int
    # Number of KPs with at least one graded answer (has_answer_records).
    # Defaults to 0 so callers building raw dicts (e.g. knowledge_graph) stay valid.
    answered: int = 0


class OutlineSummaryResponse(BaseModel):
    """大纲摘要信息，用于列表展示。"""

    id: UUID
    domain: str
    depth_type: str
    depth_label: str | None = None
    status: OutlineStatus
    is_locked: bool
    learning_mode: str = "question_first"
    kp_stats: KnowledgePointStats
    created_at: datetime
    updated_at: datetime


class OutlineListResponse(BaseModel):
    """大纲列表响应体。"""

    outlines: list[OutlineSummaryResponse]


class WeakKpResponse(BaseModel):
    """最薄弱知识点的响应体。"""

    outline_id: UUID
    outline_domain: str
    kp_id: UUID
    kp_title: str
    kp_description: str


class OutlineFinalizeResponse(BaseModel):
    """确认大纲并生成学习计划后的响应体。"""

    outline: OutlineResponse
    plan: PlanResponse


class OutlineUpdateRequest(BaseModel):
    """目标级设置更新 (当前仅学习模式; 首页配置面板与引导创建共用语义)。"""

    learning_mode: Literal["question_first", "knowledge_first"]


class LearningSummaryItem(BaseModel):
    """知识点当前学习小结；记录更新时间不等同于生成时间。"""

    kp_id: UUID
    title: str
    chapter_index: int
    chapter_title: str | None = None
    summary: str | None = None
    status: Literal["empty", "processing", "ready", "failed"]
    updating: bool = False
    record_updated_at: datetime | None = None


class OutlineLearningSummaryResponse(BaseModel):
    outline_id: UUID
    domain: str
    items: list[LearningSummaryItem]
