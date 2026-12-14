"""Grading 模块的 Pydantic 请求与响应模型。

包含作答提交、评分结果、追问对话等相关的数据结构。
单选题评分简化为对错判定，不再有等级和维度细分。
"""

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.question import Answer

# --- Enums ---


class FinalVerdict(StrEnum):
    """作答的最终判定结果。"""

    ai_correct = "ai_correct"
    ai_incorrect = "ai_incorrect"
    user_forced_correct = "user_forced_correct"
    gave_up = "gave_up"
    pending = "pending"


# --- Request schemas ---


class AnswerSubmitRequest(BaseModel):
    """用户提交答案的请求体。"""

    question_id: UUID
    user_answer: Answer | None = None
    is_give_up: bool = False
    answer_duration_seconds: float | None = Field(
        default=None,
        ge=0,
        le=3600,
        description="答题耗时(秒), 可选",
    )

    def model_post_init(self, __context: object) -> None:
        if not self.is_give_up and self.user_answer is None:
            msg = "除非放弃作答，否则 user_answer 不能为空"
            raise ValueError(msg)


class DisputeCreateRequest(BaseModel):
    """创建评分争议的请求体。"""

    message: str = Field(default="", max_length=2000)


class DisputeChatRequest(BaseModel):
    request_id: UUID
    """在争议对话中发送消息的请求体。"""

    message: str = Field(min_length=1, max_length=2000)


# --- Response schemas ---


class GradingDetail(BaseModel):
    """评分详情（简化版）：对错 + 解析。"""

    correct: bool
    explanation: str


class GradingResponse(BaseModel):
    """评分接口的响应体，包含最终判定与对错结果。

    explanation_status 标识题目自带解析的状态：
    - ready: 解析已生成，ai_grading.explanation 可直接展示
    - failed: 历史内容没有可用解析，展示标准答案
    """

    response_id: UUID
    question_id: UUID
    final_verdict: FinalVerdict
    is_correct: bool
    ai_grading: GradingDetail | None = None
    standard_answer: Answer
    user_answer: Answer | None = None
    explanation_status: str = "ready"
    mastery_score: float | None = None
    learning_result: dict | None = None
    is_bookmarked: bool = False
    current_index: int = 0
    total_questions: int = 0
    # 会话是否已结束（答完队列 或 时间预算耗尽提前结算）。
    # 前端据此跳转小结页，取代脆弱的 current_index >= total_questions 判断——
    # 预算停机会在队列走完之前结束会话。
    session_completed: bool = False


class ExplanationPollResponse(BaseModel):
    """已交付题目的解析读取结果。"""

    status: str  # ready / failed
    explanation: str | None = None


class DialogueMessage(BaseModel):
    attachment_ids: list[str] | None = None
    """争议对话中的单条消息。"""

    role: str
    content: str
    timestamp: datetime
    off_topic: bool = False


class DisputeResponse(BaseModel):
    """追问详情响应体，包含对话记录。"""

    id: UUID
    response_id: UUID
    dialogue: list[DialogueMessage]

    model_config = {"from_attributes": True}
