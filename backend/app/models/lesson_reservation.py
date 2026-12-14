"""LessonReservation(轻松一课预定)模型。

用户预定某个知识点的高质量语音课堂:
选择期望收听时间(与课堂时长), 调度器在收听时间前倒推启动生成,
生成流水线全程开启联网搜索, 审核要求融入写作 Agent 循环, 确保准点可听。
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class LessonReservation(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """轻松一课预定任务。

    支持多知识点合并课堂: kp_id 为主知识点 (旧客户端兼容锚点),
    kp_ids 为全部知识点列表 (NULL 视为 [kp_id])。

    字段说明：
    - user_id: 用户 ID
    - outline_id: 所属大纲 ID
    - kp_id: 主知识点 ID
    - kp_ids: 本次预定全部知识点 ID 列表（JSON 字符串数组；NULL 视为 [kp_id]）
    - scheduled_at: 用户期望的收听时间 (UTC)
    - start_generation_at: 倒推的生成启动时间 (scheduled_at - lead)
    - duration_minutes: 课堂时长 (5~30 分钟, 按 350 字/分换算字数)
    - requirements: 用户对课堂的个性化要求 (<=100 字)
    - status: pending / generating / ready / failed / cancelled
    - lesson_id: 生成启动后关联的课堂记录
    - fail_reason: 失败原因 (展示给用户)
    - attempts: 生成尝试次数 (超时/崩溃时最多重试一次)
    """

    request_json: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    delivery_mode: Mapped[str] = mapped_column(String(16), default="scheduled", server_default="scheduled")

    presentation_mode: Mapped[str] = mapped_column(String(16), default="audio", server_default="audio")

    __tablename__ = "lesson_reservations"
    __table_args__ = (
        Index("ix_lesson_reservations_status_start", "status", "start_generation_at"),
        Index("ix_lesson_reservations_user_status", "user_id", "status"),
    )

    ai_trace_key: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), default=uuid4, server_default=func.gen_random_uuid()
    )

    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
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
        comment="主知识点 ID",
    )
    kp_ids: Mapped[list[str] | None] = mapped_column(
        JSON,
        nullable=True,
        comment="本次预定全部知识点 ID 列表 (JSON 字符串数组; NULL 视为 [kp_id])",
    )
    scheduled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        comment="用户期望收听时间 (UTC)",
    )
    start_generation_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        comment="生成启动时间 (收听时间倒推生成耗时)",
    )
    duration_minutes: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=15,
        server_default="15",
        comment="课堂时长 (分钟, 5~30)",
    )
    requirements: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment="用户对课堂的个性化要求 (<=100 字)",
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="pending",
        comment="状态：pending(待生成)/generating(生成中)/ready(已就绪)/failed(失败)/cancelled(已取消)",
    )
    lesson_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("easy_lessons.id", ondelete="SET NULL"),
        nullable=True,
        comment="关联的课堂记录 (生成启动后写入)",
    )
    fail_reason: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        comment="失败原因 (面向用户的中文文案)",
    )
    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="生成尝试次数",
    )

    @property
    def effective_kp_ids(self) -> list[UUID]:
        """本次预定覆盖的全部知识点 (kp_ids 为 NULL 时回退到主知识点)。"""
        if self.kp_ids:
            return [UUID(str(k)) for k in self.kp_ids]
        return [self.kp_id]
