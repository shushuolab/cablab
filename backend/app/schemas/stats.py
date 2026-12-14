"""Stats 模块的 Pydantic 请求与响应模型。

包含仪表盘统计、学习进度、薄弱知识点与练习会话等相关的数据结构。
"""

from datetime import date
from uuid import UUID

from pydantic import BaseModel, Field


class StreakInfo(BaseModel):
    """连续学习天数信息。"""

    current: int = 0
    longest: int = 0


class DashboardStats(BaseModel):
    """仪表盘核心统计数据。"""

    streak: StreakInfo
    total_answers: int = 0
    total_correct_rate: float = 0.0
    overall_mastery: float = 0.0
    today_completed_count: int = 0
    # 今日实际安排题数（各活跃计划之和）— 首页 KPI 分母，包含已答与剩余
    today_target_questions: int = 0
    active_outlines_count: int = 0


class CheckInCalendar(BaseModel):
    """本月及前两个月的学习打卡记录，与连续学习天数使用同一口径。"""

    today: date
    timezone: str
    checked_dates: list[date] = Field(default_factory=list)
    current_streak: int = 0


class DailyStudyRecord(BaseModel):
    """单日的学习记录。"""

    date: str
    minutes: float
    answers: int


class MasteryDistribution(BaseModel):
    """知识点掌握度分布统计。"""

    mastered: int = 0
    partial: int = 0
    unknown: int = 0


class WeakKnowledgePoint(BaseModel):
    """薄弱知识点的详细信息。"""

    id: UUID
    title: str
    mastery_score: float | None = None
    mastery_tag: str
    outline_id: UUID
    outline_domain: str
    recent_scores: list[float] = Field(default_factory=list)


class ProgressStats(BaseModel):
    """学习进度统计信息。"""

    mastery_distribution: MasteryDistribution
    daily_study: list[DailyStudyRecord] = Field(default_factory=list)
    weak_points: list[WeakKnowledgePoint] = Field(default_factory=list)
    total_study_minutes: float = 0.0


class PracticeSessionRequest(BaseModel):
    """发起专项练习会话的请求体。"""

    outline_id: UUID | None = None
    weak_only: bool = True


class PlanTodayStats(BaseModel):
    """指定 plan 今日的学习统计。"""

    answered: int = 0
    correct_rate: float = 0.0
    new_count: int = 0
    review_count: int = 0
    today_session_id: str | None = None
    today_session_summary_status: str | None = None
