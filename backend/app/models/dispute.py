"""Dispute（追问 / Follow-up Q&A）模型。

记录用户针对答题结果向 AI 追问的对话过程。对话静默超过阈值后由内容摘要
定时任务生成 summary(单项摘要, 作为知识点学习快照的合并材料), 同一次 AI
调用还提取用户对该知识点未来出题的明确要求(question_requirements, 随摘要
重新生成而覆盖); 对话新增用户消息时摘要重置为 pending 等待重新生成。
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class Dispute(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """用户对某次答题结果进行追问的记录。

    字段说明：
    - response_id: 关联的答题记录（responses 表外键）
    - dialogue_json: 多轮追问对话的 JSON 数组，每轮包含 role / content
    - summary_status: 摘要状态 pending / generating / ready / failed / skipped
    - summary_attempts: 摘要生成尝试次数 (含失败, 用于限制重试)
    - summary: AI 生成的追问对话摘要
    - summary_generated_at: 摘要生成完成时间
    - question_requirements: 从本场对话提取的用户出题要求 [str] (与摘要同次
      AI 调用产出, 随摘要重新生成而覆盖; NULL = 未提取到)
    """

    __tablename__ = "disputes"

    response_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("responses.id"),
        nullable=False,
        index=True,
        comment="关联的答题记录 ID",
    )
    dialogue_json: Mapped[list] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        comment="追问对话历史（多轮 AI 与用户对话的 JSON 数组）",
    )
    summary_status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="pending",
        server_default="pending",
        comment="摘要状态: pending / generating / ready / failed / skipped",
    )
    summary_attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="摘要生成尝试次数(用于限制重试)",
    )
    summary: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment="AI 生成的追问对话摘要",
    )
    summary_generated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="摘要生成完成时间",
    )
    question_requirements: Mapped[list | None] = mapped_column(
        JSON,
        nullable=True,
        comment="从本场问一问对话提取的用户出题要求 [str] (随摘要重新生成而覆盖); NULL = 未提取到",
    )
