"""数据库引擎与会话管理。

提供异步 SQLAlchemy 引擎（asyncpg）和会话工厂，
所有数据库操作均通过 ``AsyncSession`` 进行。
"""

from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings

settings = get_settings()

engine = create_async_engine(
    settings.database_url,
    echo=settings.debug,
    pool_size=20,
    max_overflow=10,
)

async_session_factory = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI 依赖：每个请求提供一个数据库会话。

    请求正常结束时自动 commit；发生异常时自动 rollback 并抛出。
    """
    async with async_session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


# 安装事务材料采集钩子；默认开关关闭时不查询、不写入。
from app.services import user_profile_capture as _user_profile_capture  # noqa: E402, F401
