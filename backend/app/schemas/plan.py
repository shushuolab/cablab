"""Plan 模块的 Pydantic 请求与响应模型。

包含学习计划生成、更新、复习调度、用户设置与每日队列等相关的数据结构。
"""

from datetime import date, datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, Field

# --- Enums ---


class PlanStatus(StrEnum):
    """学习计划状态。"""

    active = "active"
    paused = "paused"
    completed = "completed"
    archived = "archived"


class ReviewScheduleStatus(StrEnum):
    """复习调度状态。"""

    pending = "pending"
    completed = "completed"
    frozen = "frozen"


# --- Request schemas ---


class PlanGenerateRequest(BaseModel):
    request_id: UUID
    """生成学习计划的请求体。"""

    outline_id: UUID
    daily_minutes: int = Field(ge=5, le=180)


class PlanUpdateRequest(BaseModel):
    """更新学习计划的请求体。"""

    daily_minutes: int | None = Field(default=None, ge=5, le=180)
    total_questions: int | None = Field(default=None, ge=1, le=50)
    status: PlanStatus | None = None
    auto_adjust_enabled: bool | None = None


# --- Response schemas ---


class QuestionStrategyResponse(BaseModel):
    """出题策略详情。"""

    difficulty_progression: str = ""
    depth_requirements: str = ""
    coherence_requirements: str = ""
    full_text: str = ""


class PlanResponse(BaseModel):
    """学习计划的完整响应信息。"""

    id: UUID
    outline_id: UUID
    user_id: UUID
    daily_minutes: int
    total_questions: int
    initial_question_count: int | None = None
    # 今日题数上限（每天首次访问安排时按历史配速冻结）；未冻结为 None
    daily_target_questions: int | None = None
    daily_target_date: date | None = None
    question_strategy: QuestionStrategyResponse
    estimated_completion_date: date | None = None
    status: PlanStatus
    new_review_ratio: dict
    auto_adjust_enabled: bool = True
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class PlanGenerateResponse(BaseModel):
    """生成学习计划后的响应体。"""

    plan: PlanResponse
    message: str


class PlanSummaryResponse(BaseModel):
    """学习计划摘要信息，用于列表展示。"""

    id: UUID
    outline_id: UUID
    daily_minutes: int
    total_questions: int
    status: PlanStatus
    estimated_completion_date: date | None = None
    auto_adjust_enabled: bool = True
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class ReviewScheduleResponse(BaseModel):
    """复习调度项的响应信息。"""

    id: UUID
    outline_id: UUID
    kp_id: UUID
    next_review_at: datetime
    interval_days: int
    completed_count: int
    status: ReviewScheduleStatus

    model_config = {"from_attributes": True}


class UserSettingsResponse(BaseModel):
    """用户学习设置的响应信息。"""

    daily_minutes: int
    voice_speed: float
    voice_auto_play: bool
    active_outline_id: UUID | None = None

    model_config = {"from_attributes": True}


class ActiveOutlineRequest(BaseModel):
    """切换当前激活大纲的请求体。"""

    outline_id: UUID | None = None


# --- Plan execution schemas ---


class DailyQueueItem(BaseModel):
    """每日学习队列中的单个知识点项。"""

    kp_id: UUID
    title: str
    mastery_tag: str
    chapter_index: int
    # 新学/复习按每日安排冻结，同一知识点多道题使用相同分类
    is_new: bool = False


class DailyQueueResponse(BaseModel):
    """每日学习队列响应体。"""

    queue: list[DailyQueueItem]
    total: int
    # 今日剩余时间预算（分钟）；保底债不以时间计，预算耗尽时为 0 但队列可能非空。
    remaining_minutes: int = 0
    # 本队列（今日剩余目标）按当日配速的预计时长（分钟）— 首页「预计」tile。
    estimated_minutes: int = 0


class ReduceRequest(BaseModel):
    """减少每日学习量的请求体。"""

    reduce_by: int = Field(default=3, ge=1, le=20)


class ReduceResponse(BaseModel):
    """减少每日学习量后的响应体。"""

    original_total: int
    new_total: int
    cut_count: int
    cut_kp_ids: list[UUID]
