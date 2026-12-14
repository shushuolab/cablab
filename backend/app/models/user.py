"""实例用户、学习偏好与管理权限。"""

from uuid import UUID as _UUID

from sqlalchemy import JSON, Boolean, Float, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class User(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """用户。

    字段说明：
    - nickname: 用户昵称
    - daily_minutes: 默认每日学习时长（分钟）
    - review_intervals: 复习间隔天数列表（默认 [1, 3, 7, 14, 30, 60]）
    - voice_speed: 语音播放倍速
    - voice_auto_play: 是否自动播放语音
    - active_outline_id: 当前激活的大纲 ID
    - is_banned: 是否封禁（封禁后登录/刷新/接口访问均被拒绝）
    """

    __tablename__ = "users"

    desired_retention: Mapped[float] = mapped_column(Float, default=0.9, server_default="0.9")

    username: Mapped[str] = mapped_column(
        String(64),
        unique=True,
        nullable=False,
        comment="登录用户名",
    )
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    nickname: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        comment="用户昵称",
    )
    daily_minutes: Mapped[int] = mapped_column(
        default=30,
        comment="默认每日学习时长（分钟）",
    )
    review_intervals: Mapped[list] = mapped_column(
        JSON,
        nullable=False,
        default=lambda: [1, 3, 7, 14, 30, 60],
        comment="复习间隔天数列表（按完成次数递增）",
    )
    voice_speed: Mapped[float] = mapped_column(
        default=1.0,
        comment="语音播放倍速",
    )
    voice_auto_play: Mapped[bool] = mapped_column(
        default=False,
        comment="是否自动播放语音",
    )
    active_outline_id: Mapped[_UUID | None] = mapped_column(
        ForeignKey("outlines.id", use_alter=True, name="fk_users_active_outline"),
        nullable=True,
        default=None,
        comment="当前激活的学习大纲 ID",
    )
    is_banned: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        comment="是否封禁（登录/刷新/接口访问均被拒绝）",
    )
