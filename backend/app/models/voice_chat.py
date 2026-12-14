"""语音对话(对答如流)持久化模型。

VoiceChatSession 对应一次 WebSocket 语音对话会话, VoiceChatMessage 逐条保存
对话原始文本(ASR 识别的用户话语与 AI 回复)。会话结束后由内容摘要定时任务
生成 summary, 供问一问等场景注入上下文。
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class VoiceChatSession(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """一次对答如流语音对话会话。

    字段说明:
    - user_id / outline_id / kp_id: 归属与知识点上下文
    - style: 对话风格 (buddy / mentor)
    - status: active (连接中) / ended (已结束)
    - turn_count: 完成的有效对话轮数
    - ended_at: 会话结束时间 (WebSocket 断开时写入)
    - summary_status: 摘要状态 pending / generating / ready / failed / skipped
    - summary_attempts: 摘要生成尝试次数 (含失败, 用于限制重试)
    - summary: AI 生成的对话摘要
    - summary_generated_at: 摘要生成完成时间

    created_at (TimestampMixin) 即会话开始时间。
    """

    __tablename__ = "voice_chat_sessions"

    evidence_snapshot: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id"),
        nullable=False,
        index=True,
        comment="用户 ID",
    )
    outline_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("outlines.id"),
        nullable=False,
        comment="所属大纲 ID",
    )
    kp_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("knowledge_points.id"),
        nullable=False,
        index=True,
        comment="知识点 ID",
    )
    style: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="buddy",
        server_default="buddy",
        comment="对话风格: buddy(学伴) / mentor(导师)",
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="active",
        server_default="active",
        comment="会话状态: active(进行中) / ended(已结束)",
    )
    turn_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="完成的有效对话轮数",
    )
    ended_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="会话结束时间",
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
        comment="AI 生成的对话摘要",
    )
    summary_generated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="摘要生成完成时间",
    )


class VoiceChatMessage(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """对答如流对话的单条原始消息。

    字段说明:
    - session_id: 所属会话 (会话删除时级联删除)
    - turn_index: 轮次序号 (从 1 开始, 同一轮 user 在前 assistant 在后)
    - role: user (ASR 识别文本) / assistant (AI 回复文本)
    - content: 消息原始文本
    """

    __tablename__ = "voice_chat_messages"

    session_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("voice_chat_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="所属语音对话会话 ID",
    )
    turn_index: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        comment="轮次序号(从 1 开始)",
    )
    role: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        comment="角色: user / assistant",
    )
    content: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        comment="消息原始文本",
    )
