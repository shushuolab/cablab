"""Response（答题记录）模型。

记录用户在某次会话中对某道题的作答、AI 评分结果及最终判定。
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, String, func
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class Response(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """答题记录。

    字段说明：
    - question_id: 关联的题目 ID
    - session_id: 关联的会话 ID
    - user_answer: 用户提交的答案文本
    - ai_grading_json: AI 评分返回的原始 JSON（含评分理由、部分得分等）
    - final_verdict: 最终判定（ai_correct / ai_incorrect / pending / disputed）
    - mastery_score: 掌握度分数（0–100），用于计算知识点掌握状态
    - answered_at: 答题时间
    - is_give_up: 用户是否放弃作答
    """

    __tablename__ = "responses"

    learning_result: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="版本化学习证据与作答前预测")

    question_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("questions.id"),
        nullable=False,
        index=True,
        comment="关联的题目 ID",
    )
    session_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("sessions.id"),
        nullable=False,
        index=True,
        comment="关联的会话 ID",
    )
    user_answer: Mapped[str | list[str] | dict[str, str] | None] = mapped_column(
        JSON,
        nullable=False,
        comment="结构化用户答案（JSON）；放弃时为 null",
    )
    ai_grading_json: Mapped[dict | None] = mapped_column(
        JSON,
        nullable=True,
        comment="AI 评分返回的原始 JSON（含评分理由、细分项等）",
    )
    final_verdict: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="pending",
        comment="最终判定：ai_correct（AI 判对）、ai_incorrect（AI 判错）、pending（待评分）、disputed（申诉中）",
    )
    mastery_score: Mapped[float | None] = mapped_column(
        Float,
        nullable=True,
        comment="掌握度分数（0–100），用于更新知识点掌握状态",
    )
    answered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        comment="答题提交时间",
    )
    is_give_up: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        comment="用户是否放弃作答",
    )
    answer_duration_seconds: Mapped[float | None] = mapped_column(
        Float,
        nullable=True,
        comment="用户答题耗时(秒), 从前端展示题目到提交答案的时间差",
    )
    engagement_seconds: Mapped[float | None] = mapped_column(
        Float,
        nullable=True,
        comment="服务端实测本题投入时长(秒): 题目交付到提交, 已 clamp; 时间预算与配速 EWMA 的记账口径",
    )
