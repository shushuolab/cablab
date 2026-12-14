"""Session 模块的 Pydantic 请求与响应模型。

包含学习会话创建、题目内容、会话摘要等相关的数据结构。
"""

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.grading import DisputeResponse, GradingResponse
from app.schemas.question import Answer, QuestionContent, QuestionType

# --- Enums ---


class SessionStatus(StrEnum):
    """学习会话状态。"""

    in_progress = "in_progress"
    completed = "completed"
    expired = "expired"


class SessionType(StrEnum):
    """学习会话类型。"""

    normal = "normal"
    practice = "practice"
    error_review = "error_review"
    review = "review"


class PollStatus(StrEnum):
    """轮询状态。"""

    pending = "pending"


# --- Request schemas ---


class SessionCreateRequest(BaseModel):
    """创建学习会话的请求体。"""

    plan_id: UUID
    type: SessionType = SessionType.normal


class ReviewSessionCreateRequest(BaseModel):
    """创建清欠复习会话的请求体。

    两项都留空 = 全局清欠; kp_id = 单知识点; outline_id = 目标内到期/待验证知识点。
    """

    kp_id: UUID | None = None
    outline_id: UUID | None = None


# --- Response schemas ---


class SessionOverview(BaseModel):
    """学习会话概览信息。"""

    new_count: int
    review_count: int
    estimated_minutes: int
    # 仅 review 会话：创建时刻的逾期欠债总数（预览/结算对账用）
    pool_total: int | None = None


class SessionResponse(BaseModel):
    """学习会话的完整响应信息。"""

    id: UUID
    plan_id: UUID | None
    user_id: UUID
    started_at: datetime
    ended_at: datetime | None = None
    completed_count: int
    status: SessionStatus
    type: SessionType
    total_questions: int
    current_index: int
    overview: SessionOverview | None = None
    summary_status: str | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class NextQuestionResponse(BaseModel):
    """获取下一道题目的响应体。"""

    question_id: UUID
    kp_id: UUID
    kp_title: str
    kp_domain: str | None = None
    target_title: str | None = None
    type: QuestionType
    content: QuestionContent
    question_index: int
    total_questions: int
    # 知识优先模式下 new/relearn 题与清欠题先展示知识卡面 (旧客户端忽略=零回归)
    show_card_first: bool = False


class SessionCardResponse(BaseModel):
    index: int
    question: NextQuestionResponse
    grading: GradingResponse | None = None
    user_answer: Answer | None = None
    dispute: DisputeResponse | None = None


class SessionCardsResponse(BaseModel):
    session: SessionResponse
    cards: list[SessionCardResponse]


class PollNextQuestionResponse(BaseModel):
    """轮询下一道题目的响应体。

    - 当 status 为 "pending" 时，表示后台仍在生成题目。
    - 当 status 为 None 时，其他字段为完整的题目信息。
    """

    status: str | None = None
    question_id: UUID | None = None
    kp_id: UUID | None = None
    kp_title: str | None = None
    kp_domain: str | None = None
    target_title: str | None = None
    type: QuestionType | None = None
    content: QuestionContent | None = None
    question_index: int | None = None
    total_questions: int | None = None

    show_card_first: bool | None = None


class SessionSummaryResponse(BaseModel):
    """学习会话结束后的摘要信息。"""

    total_answered: int
    correct_count: int
    correct_rate: float
    avg_mastery_score: float | None = None
    mastered_kps: list[str] = Field(default_factory=list)
    weak_kps: list[str] = Field(default_factory=list)


# --- Summary (AI 小结) schemas ---


class SummaryGenerateResponse(BaseModel):
    """触发 AI 小结生成的响应体。"""

    status: str  # "pending"


class SummaryPollResponse(BaseModel):
    """轮询 AI 小结生成状态的响应体。"""

    status: str  # pending / generating / ready / failed
    # 新版为 JSON 槽位字符串 (overall/highlight/suggestion), 旧数据为 Markdown;
    # 前端解析失败时按 Markdown 兜底渲染
    content: str | None = None
    generated_at: datetime | None = None


class QuestionDetail(BaseModel):
    """单题详情(用于小结页面展示)。"""

    question_id: UUID
    kp_title: str
    stem: str
    user_answer: str
    correct_answer: str
    is_correct: bool
    mastery_score: float | None = None
    learning_result: dict | None = None
    answer_duration_seconds: float | None = None


class SessionDetailSummary(BaseModel):
    """扩展的会话摘要, 含每题详情、答题用时和 AI 小结状态/内容。"""

    outline_id: UUID | None = None
    unanswered_count: int = 0

    total_answered: int
    correct_count: int
    correct_rate: float
    avg_mastery_score: float | None = None
    mastered_kps: list[str] = Field(default_factory=list)
    weak_kps: list[str] = Field(default_factory=list)
    question_details: list[QuestionDetail] = Field(default_factory=list)
    # AI 小结: ready 时 content/generated_at 有值, 否则为 None, 前端继续轮询
    # summary_content 新版为 JSON 槽位字符串, 旧数据为 Markdown (前端兜底渲染)
    summary_status: str = "pending"  # pending / generating / ready / failed
    summary_content: str | None = None
    summary_generated_at: datetime | None = None
    # review 会话：结算时刻重算的剩余欠债数（>0 时前端提供"继续清欠"）
    session_type: str = "normal"
    review_pool_remaining: int | None = None


class QuestionRegenerationRequest(BaseModel):
    request_id: UUID
    question_id: UUID
