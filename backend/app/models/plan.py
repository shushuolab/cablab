"""Plan（学习计划）模型。

基于某个已锁定的学习大纲生成的每日学习安排，
控制每天题目数量、题型分布和复习比例。
"""

from datetime import date
from uuid import UUID

from sqlalchemy import JSON, Boolean, Date, Float, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class Plan(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """学习计划。

    字段说明：
    - outline_id: 关联的大纲 ID
    - user_id: 用户 ID
    - daily_minutes: 每日目标学习时长（分钟）
    - total_questions: 每天生成的题目总数
    - question_strategy: 出题策略 JSON（难度分布等）
    - estimated_completion_date: 预计完成日期
    - status: 计划状态（active / completed / paused）
    - new_review_ratio: 新题与复习题比例（如 {"new": 0.6, "review": 0.4}）
    - auto_adjust_enabled: 是否启用每周自动调整比例
    """

    __tablename__ = "plans"

    initial_question_count: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="首次生成每日安排时使用的题数; 后续按实际配速计算"
    )
    daily_schedule: Mapped[dict | None] = mapped_column(
        JSON, nullable=True, comment="每日冻结安排：日期、题目槽位、新学分类、配速及迁移前已答数"
    )

    outline_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("outlines.id"),
        nullable=False,
        index=True,
        comment="关联的学习大纲 ID",
    )
    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id"),
        nullable=False,
        index=True,
        comment="用户 ID",
    )
    daily_minutes: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        comment="每日目标学习时长（分钟）",
    )
    total_questions: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=10,
        comment="每天生成的题目总数",
    )
    question_strategy: Mapped[dict] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
        comment="出题策略配置 JSON（难度分布、考察角度等）",
    )
    estimated_completion_date: Mapped[date | None] = mapped_column(
        Date,
        nullable=True,
        comment="预计完成日期（AI 生成计划时估算）",
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="active",
        comment="计划状态：active（进行中）、completed（已完成）、paused（已暂停）",
    )
    new_review_ratio: Mapped[dict] = mapped_column(
        JSON,
        nullable=False,
        default=lambda: {"new": 0.6, "review": 0.4},
        comment="新题与复习题比例（如 {'new': 0.6, 'review': 0.4}）",
    )
    auto_adjust_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        comment="是否启用每周自动调整新旧题比例",
    )
    last_auto_adjust_date: Mapped[date | None] = mapped_column(
        Date,
        nullable=True,
        comment="最近一次自动比例调整的本地日期; 同一天重复触发直接跳过",
    )
    pace_seconds_ewma: Mapped[float | None] = mapped_column(
        Float,
        nullable=True,
        comment="单题耗时 EWMA(秒) — 实测答题配速滚动估计; NULL=尚未校准, 队列构建用默认常数",
    )
    daily_target_date: Mapped[date | None] = mapped_column(
        Date,
        nullable=True,
        comment="daily_target_questions 对应的本地日期; 跨天后首次访问每日安排重算上限",
    )
    daily_target_questions: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        comment="今日目标题数 = round(daily_minutes*60/配速), 每天首次加载安排时按历史配速定; 当天固定",
    )
