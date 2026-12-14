"""基础模型类与通用字段 Mixin。

所有具体模型应继承 Base，无需单独声明 id / created_at / updated_at。
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """SQLAlchemy 声明式基类，所有 ORM 模型均继承此类。"""

    pass


class TimestampMixin:
    """时间戳 Mixin，自动添加 created_at / updated_at 字段。"""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        comment="记录创建时间",
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        comment="记录最后更新时间",
    )


class UUIDPrimaryKeyMixin:
    """主键 Mixin，使用 UUID 作为主键。"""

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
        comment="全局唯一标识符（UUID），作为主键",
    )
