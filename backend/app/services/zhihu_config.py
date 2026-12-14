"""Database-backed configuration; secrets never leave the backend."""

from dataclasses import dataclass, field

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.models.zhihu import ZhihuAPIConfig


class ZhihuNotConfiguredError(RuntimeError):
    pass


@dataclass(frozen=True)
class ZhihuRuntimeConfig:
    access_secret: str = field(repr=False)
    timeout_seconds: int


async def load_runtime_config() -> ZhihuRuntimeConfig:
    secret = get_settings().zhihu_access_secret
    if secret and secret.get_secret_value():
        return ZhihuRuntimeConfig(secret.get_secret_value(), 30)
    # Existing instances may already have a search configuration in the database.
    async with async_session_factory() as db:
        config = await db.get(ZhihuAPIConfig, 1)
        if not config or not config.enabled or not config.access_secret:
            raise ZhihuNotConfiguredError("知乎搜索服务未启用或未配置密钥")
        return ZhihuRuntimeConfig(config.access_secret, config.timeout_seconds)
