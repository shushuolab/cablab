"""知乎运行时优先读取实例配置，兼容已有数据库中的凭据。"""

from uuid import uuid4

import pytest
import pytest_asyncio
from app.core.config import get_settings
from app.core.database import engine
from app.models.zhihu import ZhihuAPIConfig
from app.services import zhihu_config
from app.services.zhihu_config import ZhihuNotConfiguredError, load_runtime_config
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

SECRET = "test-zhihu-secret-123456789"


@pytest_asyncio.fixture
async def config_db(monkeypatch):
    namespace = "test_zhihu_" + uuid4().hex
    async with engine.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA "{namespace}"'))
    isolated = create_async_engine(
        get_settings().database_url, connect_args={"server_settings": {"search_path": namespace}}
    )
    factory = async_sessionmaker(isolated, expire_on_commit=False)
    try:
        async with isolated.begin() as connection:
            await connection.run_sync(ZhihuAPIConfig.__table__.create)
        monkeypatch.setattr(zhihu_config, "async_session_factory", factory)
        monkeypatch.setattr(get_settings(), "zhihu_access_secret", None)
        yield factory
    finally:
        await isolated.dispose()
        async with engine.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{namespace}" CASCADE'))
        await engine.dispose()


@pytest.mark.asyncio
async def test_search_config_uses_environment_and_existing_catalog(config_db, monkeypatch):
    with pytest.raises(ZhihuNotConfiguredError):
        await load_runtime_config()
    async with config_db.begin() as db:
        db.add(ZhihuAPIConfig(id=1, enabled=True, access_secret=SECRET, timeout_seconds=18))
    config = await load_runtime_config()
    assert (config.access_secret, config.timeout_seconds) == (SECRET, 18)
    monkeypatch.setattr(get_settings(), "zhihu_access_secret", SecretStr("new-secret"))
    config = await load_runtime_config()
    assert (config.access_secret, config.timeout_seconds) == ("new-secret", 30)
    assert "new-secret" not in repr(config)
