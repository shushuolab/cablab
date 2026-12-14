"""Shared credentials for the two official Zhihu search APIs."""

from sqlalchemy import Boolean, CheckConstraint, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class ZhihuAPIConfig(TimestampMixin, Base):
    __tablename__ = "zhihu_api_config"
    __table_args__ = (CheckConstraint("id = 1", name="ck_zhihu_api_config_singleton"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1, autoincrement=False)
    access_secret: Mapped[str] = mapped_column(String(512), default="", comment="仅供后端使用的 Access Secret")
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    timeout_seconds: Mapped[int] = mapped_column(Integer, default=30)
