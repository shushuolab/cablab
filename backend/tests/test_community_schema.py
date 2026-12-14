"""社区版首装数据库保留学习数据关系和向量搜索支持。"""

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from app.core.database import engine
from app.models.base import Base
from sqlalchemy import inspect, text


@pytest.mark.asyncio
async def test_community_schema():
    async with engine.connect() as conn:
        assert await conn.scalar(text("SELECT 1 FROM pg_extension WHERE extname = 'vector'"))
        tables = set(await conn.run_sync(lambda sql: inspect(sql).get_table_names()))
        assert {"users", "questions", "resource_items", "background_jobs", "generation_operations"} <= tables
        assert {
            "verification_codes",
            "execution_nodes",
            "subscription_plans",
            "credit_accounts",
            "rate_limit_events",
            "app_versions",
            "tts_voices",
            "xp_action_configs",
            "xp_transactions",
        }.isdisjoint(tables)
        assert {
            "ai_available_models",
            "ai_function_points",
            "ai_function_point_groups",
            "user_ai_model_overrides",
        }.isdisjoint(tables)
        columns = await conn.run_sync(lambda sql: inspect(sql).get_columns("generation_operations"))
        assert "request_limits" not in {column["name"] for column in columns}
        user_columns = await conn.run_sync(lambda sql: inspect(sql).get_columns("users"))
        assert "total_xp" not in {column["name"] for column in user_columns}
        for table in ("lesson_reservations", "lesson_schedules"):
            columns = await conn.run_sync(lambda sql, name=table: inspect(sql).get_columns(name))
            assert "voice_type" not in {column["name"] for column in columns}
        keys = await conn.run_sync(lambda sql: inspect(sql).get_foreign_keys("users"))
        assert any(key["referred_table"] == "outlines" for key in keys)


@pytest.mark.asyncio
async def test_initial_schema_matches_current_models():
    async with engine.connect() as conn:
        tables = set(await conn.run_sync(lambda sql: inspect(sql).get_table_names()))
        assert tables - {"alembic_version"} == set(Base.metadata.tables)
        differences = await conn.run_sync(
            lambda sql: compare_metadata(MigrationContext.configure(sql, opts={"compare_type": True}), Base.metadata)
        )
        assert differences == []


def test_learning_api_has_no_admin_routes():
    from app.main import app

    paths = set(app.openapi()["paths"])
    assert not any("admin" in path.split("/") for path in paths)
    assert "/api/v1/ai-models/config" not in paths
    assert "/api/v1/voices" not in paths
    assert "/api/v1/app/version" not in paths
    assert not any(path.startswith("/api/v1/xp") for path in paths)
    user_properties = app.openapi()["components"]["schemas"]["UserInfoResponse"]["properties"]
    assert {"level", "tier_name", "total_xp"}.isdisjoint(user_properties)
