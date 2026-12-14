"""掌握 tab 的响应契约。

与前端 `frontend/src/types/mastery.ts` 一一对应(snake_case,遵循全站约定)。
业务含义见实施计划「业务流程线」:三档状态、欠债/本轮/剩余三个数字各归其位。
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class MasteryForecast(BaseModel):
    kind: Literal["improve", "tomorrow", "coverage", "maintain", "unstarted", "resume", "not_scheduled"]
    source: Literal["supplement", "daily"] = "supplement"
    questions: int | None = Field(default=None, gt=0)
    strength: float | None = Field(default=None, ge=0, le=100)


class DailyLearningStatus(BaseModel):
    status: Literal["not_started", "in_progress", "completed", "unavailable"] = "unavailable"
    remaining_questions: int = 0


class KpMasteryResponse(BaseModel):
    """单个知识点的记忆状态(掌握页列表一行 / 天际线一根柱)。"""

    id: UUID
    title: str
    domain: str
    outline_id: UUID
    strength: float
    state: str  # solid / due / fading
    last_reviewed_days_ago: int | None = None
    days_overdue: int = 0
    stage: str = "unassessed"
    stage_label: str = "学习中"
    needs_verification: bool = True
    stability_days: float | None = None
    curve: list[dict] = Field(default_factory=list)
    evidence_days: int = 0
    assessment_available: bool = False
    curve_preliminary: bool = True
    next_review_at: datetime | None = None
    target_details: list[dict] = Field(default_factory=list)
    recent_attempts: list[dict] = Field(default_factory=list)
    forecast: MasteryForecast | None = None


class GoalMasteryResponse(BaseModel):
    outline_id: UUID
    title: str
    status: str
    plan_id: UUID | None = None
    total_kps: int
    practiced_kps: int
    strength: float
    assessment_available: bool
    review_count: int
    review_questions: int
    next_review_at: datetime | None = None
    review_session_id: UUID | None = None
    forecast: MasteryForecast
    daily_remaining: int = 0
    daily_status: Literal["not_started", "in_progress", "completed", "unavailable"] = "unavailable"


class MasteryCounts(BaseModel):
    """三档状态计数。fading 即欠债数(清欠 CTA 的唯一来源)。"""

    solid: int = 0
    due: int = 0
    fading: int = 0


class DueTodayOutline(BaseModel):
    """今日到期按目标聚合 —— 「今日之约」卡,归日常学习线消化。"""

    outline_id: UUID
    title: str
    plan_id: UUID | None = None
    count: int


class MasteryOverviewResponse(BaseModel):
    overall_strength: float
    assessment_available: bool = False
    delta_week_pp: float | None = None  # 综合强度较 7 天前变化(百分点)
    total_kps: int  # 已作答(有记忆状态)的知识点数
    active_outlines: int  # 天际线覆盖的目标数
    unstarted_count: int  # 未作答知识点数(仅展示,不入池)
    review_round_size: int  # 单场清欠上限(服务端配置)
    counts: MasteryCounts
    due_today_by_outline: list[DueTodayOutline] = Field(default_factory=list)
    updated_at: datetime


class RetentionPointResponse(BaseModel):
    week_label: str  # 周起始日 "M.D"
    value: float  # 该周重测正确率 %


class RetentionTrendResponse(BaseModel):
    points: list[RetentionPointResponse] = Field(default_factory=list)
    current: float | None = None
    delta_month_pp: float | None = None  # 最新周较 4 周前(百分点)


class MasteryMilestoneResponse(BaseModel):
    icon: str
    title: str
    desc: str


class MasteryDashboardResponse(BaseModel):
    daily_learning: DailyLearningStatus = Field(default_factory=DailyLearningStatus)
    overview: MasteryOverviewResponse
    kps: list[KpMasteryResponse] = Field(default_factory=list)
    retention: RetentionTrendResponse
    milestones: list[MasteryMilestoneResponse] = Field(default_factory=list)
    goals: list[GoalMasteryResponse] = Field(default_factory=list)
