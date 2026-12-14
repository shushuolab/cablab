"""在独立数据库运行回归，保留开发账号和学习数据；不把数据库凭据写到命令行。

从 backend 运行：
DEBUG=false PYTHONPATH=. conda run -n cablab python ../scripts/testing/run_backend_tests.py tests/test_health.py -q
conda run -n cablab python ../scripts/testing/run_backend_tests.py --coverage
"""

import argparse
import asyncio
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import asyncpg
from coverage_gate import check_coverage_installed, run_coverage
from sqlalchemy.engine import URL, make_url


def database_source(settings_file: str | None = None) -> URL:
    from app.core.config import Settings

    settings = Settings(debug=False, **({"_env_file": settings_file} if settings_file else {}))
    source = make_url(settings.database_url)
    if source.host not in {"localhost", "127.0.0.1", "::1"} or "host" in source.query:
        raise SystemExit("回归数据库仅允许创建在本地开发数据库服务上")
    return source


async def connect_to_postgres(source: URL) -> asyncpg.Connection:
    return await asyncpg.connect(
        host=source.host,
        port=source.port or 5432,
        user=source.username,
        password=source.password,
        database="postgres",
        timeout=10,
    )


async def ensure_database(
    source: URL, name: str, *, fresh: bool = False, temporary: bool = False
) -> None:
    connection = await connect_to_postgres(source)
    created = False
    try:
        if fresh:
            active = await connection.fetchval(
                "SELECT count(*) FROM pg_stat_activity WHERE datname=$1", name
            )
            if active:
                raise SystemExit("测试数据库仍有连接，不能重建；请先结束另一次回归")
            await connection.execute(f'DROP DATABASE IF EXISTS "{name}"')
        if temporary or not await connection.fetchval(
            "SELECT 1 FROM pg_database WHERE datname=$1", name
        ):
            await connection.execute(f'CREATE DATABASE "{name}"')
            created = True
        await connection.execute(f"ALTER DATABASE \"{name}\" SET lock_timeout = '10s'")
        await connection.execute(
            f"ALTER DATABASE \"{name}\" SET statement_timeout = '90s'"
        )
    except BaseException:
        if temporary and created:
            await connection.execute(f'DROP DATABASE "{name}" WITH (FORCE)')
        raise
    finally:
        await connection.close()


async def drop_database(source: URL, name: str) -> None:
    connection = await connect_to_postgres(source)
    try:
        await connection.execute(f'DROP DATABASE "{name}" WITH (FORCE)')
    finally:
        await connection.close()


async def _seed_default_users() -> None:
    """启动时确保 3 个默认测试用户存在（按用户名检查，缺失则创建）。"""
    from app.core.database import async_session_factory
    from app.core.security import get_password_hash
    from app.models.user import User
    from sqlalchemy import select

    async with async_session_factory() as db:
        default_users = [
            {
                "username": "alice",
                "password": "123456",
                "nickname": "Alice",
            },
            {"username": "bob", "password": "123456", "nickname": "Bob"},
            {"username": "charlie", "password": "123456", "nickname": "Charlie"},
        ]
        created = 0
        for u in default_users:
            result = await db.execute(
                select(User).where(User.username == u["username"])
            )
            if result.scalar_one_or_none() is None:
                user = User(
                    username=u["username"],
                    password_hash=get_password_hash(u["password"]),
                    nickname=u["nickname"],
                )
                db.add(user)
                created += 1
        if created > 0:
            await db.commit()


async def seed():
    from app.core.database import engine

    await _seed_default_users()
    await engine.dispose()


def run_tests(
    args: list[str],
    env: dict[str, str],
    *,
    coverage: bool,
    report_path: Path | None = None,
) -> int:
    for command in (
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        [sys.executable, __file__, "--seed"],
    ):
        result = subprocess.run(command, env=env, check=False)
        if result.returncode:
            return result.returncode
    if args == ["--setup-only"]:
        return 0
    if coverage:
        return run_coverage(
            args or ["-q"],
            thresholds={"app": (88, 75)},
            env=env,
            report_path=report_path,
            concurrency=("greenlet", "thread"),
        )
    return subprocess.run(
        [sys.executable, "-m", "pytest", *args], env=env, check=False
    ).returncode


def main() -> int:
    if sys.argv[1:] == ["--seed"]:
        asyncio.run(seed())
        return 0
    if not Path("alembic.ini").is_file():
        raise SystemExit("请从 backend 目录运行")
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--coverage", action="store_true")
    parser.add_argument("--coverage-json", type=Path)
    parser.add_argument("--fresh", action="store_true")
    options, args = parser.parse_known_args()
    coverage = options.coverage
    if options.coverage_json is not None and not coverage:
        parser.error("--coverage-json 需要同时启用 --coverage")
    if coverage and args == ["--setup-only"]:
        parser.error("--coverage 需要实际运行测试")
    if coverage and not check_coverage_installed():
        return 1

    backend = Path.cwd()
    sys.path.insert(0, str(backend))
    source = database_source(os.environ.get("CABLAB_TEST_SETTINGS_FILE"))
    name = (
        f"cablab_community_coverage_{uuid4().hex}"
        if coverage
        else "cablab_community_test"
    )
    if name == source.database:
        raise SystemExit("开发数据库和回归测试数据库必须使用不同的名称")
    env = {
        **os.environ,
        "DEBUG": "false",
        "DATABASE_URL": source.set(database=name).render_as_string(hide_password=False),
        "PYTHONUNBUFFERED": "1",
        "RESOURCE_DISCOVERY_ENABLED": "false",
    }
    asyncio.run(
        ensure_database(
            source, name, fresh=options.fresh and not coverage, temporary=coverage
        )
    )
    print(f"测试数据库 {name}", flush=True)
    try:
        with TemporaryDirectory(prefix="cablab-backend-tests-") as directory:
            env.update(
                PYTHONPATH=str(backend),
                DEFAULT_TIMEZONE="Asia/Shanghai",
                STORAGE_TYPE="local",
                STORAGE_LOCAL_PATH=str(Path(directory) / "storage"),
                LOG_DIR=str(Path(directory) / "logs"),
                AI_BASE_URL="",
                AI_API_KEY="",
                AI_TEXT_MODEL="",
                AI_EMBEDDING_MODEL="",
                AI_IMAGE_MODEL="",
                AI_EMBEDDING_BASE_URL="",
                AI_EMBEDDING_API_KEY="",
                AI_IMAGE_BASE_URL="",
                AI_IMAGE_API_KEY="",
                DASHSCOPE_MCP_API_KEY="",
                VOICE_MODEL_BASE_URL="",
                VOICE_MODEL_API_KEY="",
            )
            return run_tests(
                args, env, coverage=coverage, report_path=options.coverage_json
            )
    finally:
        if coverage:
            asyncio.run(drop_database(source, name))


if __name__ == "__main__":
    raise SystemExit(main())
