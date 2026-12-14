"""Real PostgreSQL lifecycle checks in a private schema; external model/GPU work is stubbed."""

import asyncio
from datetime import timedelta
from uuid import uuid4

import app.main  # noqa: F401 -- register the complete model graph before creating an isolated schema
import pytest
import pytest_asyncio
from app.core.clock import now, today
from app.core.config import get_settings
from app.models.base import Base
from app.models.easy_lesson import EasyLesson
from app.models.guided_outline import GuidedOutlineDraft
from app.models.knowledge_point import KnowledgePoint
from app.models.learning import QuestionAttempt
from app.models.lesson_reservation import LessonReservation
from app.models.outline import Outline
from app.models.user import User
from app.services import easy_lesson_service as lessons
from app.services.ai_tracing import current_trace, resource_trace
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


@pytest_asyncio.fixture
async def private_db(monkeypatch):
    schema = "test_ai_trace_" + uuid4().hex
    admin = create_async_engine(get_settings().database_url)
    async with admin.begin() as conn:
        await conn.execute(text(f"CREATE SCHEMA {schema}"))
    engine = create_async_engine(
        get_settings().database_url, connect_args={"server_settings": {"search_path": schema + ",public"}}
    )
    from app.models.generation import GenerationOperation

    tables = {
        model.__table__
        for model in (
            GenerationOperation,
            User,
            Outline,
            KnowledgePoint,
            GuidedOutlineDraft,
            EasyLesson,
            LessonReservation,
            QuestionAttempt,
        )
    }
    while dependencies := {fk.column.table for table in tables for fk in table.foreign_keys} - tables:
        tables.update(dependencies)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            # public is on the path for pgvector; do not let has_table() reuse its application tables.
            assert (await conn.execute(text("SELECT current_schema()"))).scalar_one() == schema
            await conn.run_sync(lambda sync: Base.metadata.create_all(sync, tables=list(tables), checkfirst=False))
        monkeypatch.setattr("app.core.database.async_session_factory", factory)
        monkeypatch.setattr(lessons, "async_session_factory", factory)
        yield factory, engine
    finally:
        await engine.dispose()
        async with admin.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        await admin.dispose()


async def seed(factory):
    async with factory() as db:
        owner = User(password_hash="disabled-test-account", username="trace-test", nickname="追踪验证")
        db.add(owner)
        await db.flush()
        outline = Outline(user_id=owner.id, domain="追踪测试", depth_type="standard")
        db.add(outline)
        await db.flush()
        kp = KnowledgePoint(outline_id=outline.id, title="测试知识点", chapter_index=0)
        db.add(kp)
        await db.commit()
        return owner, outline, kp


@pytest.mark.asyncio
async def test_failed_instant_lesson_keeps_trace_through_validation_failure_and_recreation(private_db, monkeypatch):
    factory, _ = private_db
    user, outline, kp = await seed(factory)
    key, old_id = uuid4(), uuid4()
    async with factory() as db:
        old = EasyLesson(
            id=old_id,
            user_id=user.id,
            outline_id=outline.id,
            kp_id=kp.id,
            status="failed",
            lesson_date=today(),
            ai_trace_key=key,
        )
        db.add(old)
        await db.commit()
    observed = []

    async def validate(db, user_id, requirements):
        observed.append(current_trace.get())
        if requirements == "invalid":
            raise ValueError("验证失败")

    monkeypatch.setattr("app.services.lesson_reservation_service._validate_requirement", validate)

    def launch(lesson_id, work):
        work.close()
        done = asyncio.get_running_loop().create_future()
        done.set_result(None)
        return done

    monkeypatch.setattr(lessons.lesson_tasks, "launch", launch)
    async with factory() as db:
        with pytest.raises(ValueError, match="验证失败"):
            await lessons.start_lesson_preparation(
                db, user, [kp.id], outline.id, requirements="invalid", request_id=uuid4()
            )
        assert await db.get(EasyLesson, old_id) is not None
        rebuilt = await lessons.start_lesson_preparation(
            db, user, [kp.id], outline.id, requirements="valid", request_id=uuid4()
        )
        assert rebuilt.id != old_id and rebuilt.ai_trace_key != key
        assert await db.get(EasyLesson, old_id) is not None
        assert observed[0] != observed[1]
        assert observed[1] == await resource_trace(db, "lesson", rebuilt)


@pytest.mark.asyncio
async def test_reserved_lesson_creation_and_failure_rebuild_keep_reservation_trace(private_db, monkeypatch):
    factory, _ = private_db
    user, outline, kp = await seed(factory)
    async with factory() as db:
        reservation = LessonReservation(
            user_id=user.id,
            outline_id=outline.id,
            kp_id=kp.id,
            scheduled_at=now() + timedelta(days=1),
            start_generation_at=now(),
            duration_minutes=5,
        )
        db.add(reservation)
        await db.flush()
        from app.services.lesson_operations import reserve_lesson

        await reserve_lesson(db, user.id, reservation.ai_trace_key, 5, "audio", outline_id=outline.id)
        first, generate = await lessons.create_reserved_lesson(db, reservation)
        assert generate and first.ai_trace_key == reservation.ai_trace_key
        first.status = "failed"
        await db.flush()
        next_lesson, generate = await lessons.create_reserved_lesson(db, reservation)
        assert generate and first.id != next_lesson.id
        assert first.ai_trace_key == next_lesson.ai_trace_key == reservation.ai_trace_key
