"""Outline（学习大纲）模型。

描述用户想要学习的知识领域及其章节结构，
是生成 Plan（学习计划）和 KnowledgePoint（知识点）的上级对象。
"""

from uuid import UUID, uuid4

from sqlalchemy import JSON, Boolean, ForeignKey, Integer, String, func
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class Outline(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """学习大纲。

    字段说明：
    - user_id: 创建者（用户）ID
    - domain: 知识领域（如 "Python", "机器学习"）
    - depth_type: 深度档位 slug（AI 按主题自由生成 3-6 档；存量数据为旧五值枚举 fundamental / deep_dive / hands_on / theoretical / comprehensive）
    - chapters_json: 章节结构 JSON，包含标题和下属知识点 ID 列表
    - status: 大纲状态（active / paused / archived）
    - is_locked: 是否已锁定（锁定后禁止编辑章节结构）
    """

    __tablename__ = "outlines"

    revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    ai_trace_key: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), default=uuid4, server_default=func.gen_random_uuid()
    )

    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id"),
        nullable=False,
        index=True,
        comment="创建者用户 ID",
    )
    domain: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        comment="知识领域名称（如 Python、机器学习）",
    )
    depth_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="fundamental",
        comment="深度类型：fundamental（基础）、standard（标准）、advanced（进阶）",
    )
    chapters_json: Mapped[dict] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
        comment="章节结构 JSON（包含各章标题及下属知识点 ID 列表）",
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="active",
        comment="大纲状态：active（进行中）、paused（已暂停）、archived（已归档）",
    )
    is_locked: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        comment="是否已锁定（锁定后禁止修改章节结构，可生成计划）",
    )
    depth_options_json: Mapped[list | None] = mapped_column(
        JSON,
        nullable=True,
        comment="深度选项缓存（AI 引导式创建 commit 时从草稿写入）",
    )
    learning_preferences: Mapped[dict | None] = mapped_column(
        JSON,
        nullable=True,
        comment="学习偏好(风格标签/备注, 引导式创建时采集), 未填写时为 NULL",
    )
    learning_mode: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="question_first",
        server_default="question_first",
        comment="学习模式: question_first(先练后学) / knowledge_first(先学后练)",
    )
