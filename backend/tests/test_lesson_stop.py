"""Stop real lesson task trees before deleting their records and storage."""

import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
from app.api import deps
from app.core.clock import now, today
from app.core.database import async_session_factory, engine
from app.main import app
from app.models.easy_lesson import EasyLesson
from app.models.knowledge_point import KnowledgePoint
from app.models.lesson_reservation import LessonReservation
from app.models.lesson_schedule import LessonSchedule, LessonScheduleRun
from app.models.outline import Outline
from app.models.user import User
from app.services import easy_lesson_service as service
from app.services import lesson_scheduler, lesson_tasks
from app.services.script_generator import LessonSection
from app.services.storage import LocalStorageBackend
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from tests.lesson_helpers import prepare_lesson

USERNAME = "lesson_stop_test"


async def purge():
    async with async_session_factory() as db:
        uid = (await db.execute(select(User.id).where(User.username == USERNAME))).scalar_one_or_none()
        if uid:
            await db.execute(delete(LessonSchedule).where(LessonSchedule.user_id == uid))
            await db.execute(delete(LessonReservation).where(LessonReservation.user_id == uid))
            await db.execute(delete(EasyLesson).where(EasyLesson.user_id == uid))
            outlines = select(Outline.id).where(Outline.user_id == uid)
            await db.execute(delete(KnowledgePoint).where(KnowledgePoint.outline_id.in_(outlines)))
            await db.execute(delete(Outline).where(Outline.user_id == uid))
            await db.execute(delete(User).where(User.id == uid))
            await db.commit()


@pytest_asyncio.fixture
async def seeded(tmp_path, monkeypatch):
    await purge()
    storage = LocalStorageBackend(str(tmp_path))
    monkeypatch.setattr(service, "get_storage_backend", lambda: storage)
    async with async_session_factory() as db:
        user = User(password_hash="disabled-test-account", id=uuid4(), username=USERNAME, nickname="停止测试")
        db.add(user)
        await db.flush()
        outline = Outline(id=uuid4(), user_id=user.id, domain="停止测试")
        db.add(outline)
        await db.flush()
        kp = KnowledgePoint(id=uuid4(), outline_id=outline.id, title="停止测试", chapter_index=0, order_index=0)
        db.add(kp)
        await db.flush()
        lesson = EasyLesson(
            id=uuid4(), user_id=user.id, outline_id=outline.id, kp_id=kp.id, status="preparing", lesson_date=today()
        )
        db.add(lesson)
        await db.flush()
        await prepare_lesson(db, lesson)
        await db.commit()
    app.dependency_overrides[deps.get_current_user] = lambda: user
    try:
        yield user, outline, kp, lesson, storage
    finally:
        app.dependency_overrides.pop(deps.get_current_user, None)
        # Tests always release their own blocked generation/cleanup before teardown.
        await lesson_tasks.cancel_and_wait(lesson.id)
        await purge()
        await engine.dispose()


async def reserve(data):
    user, outline, kp, lesson, _ = data
    async with async_session_factory() as db:
        rule = LessonSchedule(
            id=uuid4(),
            user_id=user.id,
            outline_id=outline.id,
            local_time="08:00",
            timezone="Asia/Shanghai",
            duration_minutes=5,
            enabled=True,
            next_scheduled_at=now() + timedelta(days=1),
        )
        db.add(rule)
        reservation = LessonReservation(
            id=uuid4(),
            user_id=user.id,
            outline_id=outline.id,
            kp_id=kp.id,
            scheduled_at=now() + timedelta(hours=1),
            start_generation_at=now(),
            duration_minutes=5,
            status="generating",
            lesson_id=lesson.id,
            ai_trace_key=lesson.ai_trace_key,
        )
        db.add(reservation)
        await db.flush()
        run = LessonScheduleRun(
            id=uuid4(), schedule_id=rule.id, local_date=today(), reservation_id=reservation.id, result="已安排"
        )
        db.add(run)
        await db.commit()
        return reservation, rule, run


@pytest.mark.asyncio
@pytest.mark.parametrize("reserved", [False, True])
async def test_agent_is_cancelled_before_deletion(seeded, monkeypatch, reserved):
    user, _, _, lesson, storage = seeded
    started, exited = asyncio.Event(), asyncio.Event()

    async def generate(**kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            exited.set()

    monkeypatch.setattr(service, "generate_lesson_script", generate)
    monkeypatch.setattr(service, "generate_reserved_lesson_script", generate)
    reservation = rule = run = None
    if reserved:
        reservation, rule, run = await reserve(seeded)
        lesson_scheduler._launch_generation(lesson.id, reservation.id)
    else:
        lesson_tasks.launch(lesson.id, service._prepare_lesson(lesson.id))
    await asyncio.wait_for(started.wait(), 5)
    original_delete = storage.delete

    async def guarded_delete(key):
        assert exited.is_set(), "The Agent must exit before any deletion"
        await original_delete(key)

    monkeypatch.setattr(storage, "delete", guarded_delete)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(f"/api/v1/easy-lessons/{lesson.id}/stop")
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "deleted"
        assert (await client.post(f"/api/v1/easy-lessons/{lesson.id}/stop")).status_code == 200
        assert (await client.get(f"/api/v1/easy-lessons/{lesson.id}")).status_code == 404
    async with async_session_factory() as db:
        assert await db.get(EasyLesson, lesson.id) is None
        assert not (await service.list_library_lessons(db, user.id))["items"]
        if reserved:
            assert await db.get(LessonReservation, reservation.id) is None
            kept_rule = await db.get(LessonSchedule, rule.id)
            assert kept_rule.enabled and kept_rule.next_scheduled_at == rule.next_scheduled_at
            receipt = await db.get(LessonScheduleRun, run.id)
            assert receipt.reservation_id is None and receipt.result == "本次备课已停止"
            before = (await db.execute(select(LessonReservation.id))).scalars().all()
            kept_rule.next_scheduled_at = now() + timedelta(minutes=1)
            await lesson_scheduler._propagate_lesson_states(db)
            await lesson_scheduler._sweep_stale_generating(db)
            from app.services.lesson_schedule import materialize

            await materialize(db, kept_rule, await db.get(Outline, rule.outline_id))
            assert (await db.execute(select(LessonReservation.id))).scalars().all() == before
    assert not (storage.base_path / f"{lesson.id}.mp3").exists()
    assert not (storage.base_path / f"{lesson.id}.mp3.done").exists()

    if not reserved:

        async def no_model(_lesson_id, **kwargs):
            return None

        monkeypatch.setattr(service, "_prepare_lesson", no_model)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            created = await client.post(
                "/api/v1/easy-lessons/prepare",
                json={
                    "request_id": str(uuid4()),
                    "kp_id": str(lesson.kp_id),
                    "outline_id": str(lesson.outline_id),
                },
            )
        assert created.status_code == 200, created.text
        assert created.json()["lesson_id"] != str(lesson.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("reserved", [False, True])
async def test_tts_and_immediate_child_worker_are_joined(seeded, monkeypatch, reserved):
    user, _, _, lesson, storage = seeded
    started, exited = asyncio.Event(), asyncio.Event()
    agent_exited = asyncio.Event()

    async def tts(*args, **kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
            yield b"unreachable"
        finally:
            exited.set()

    async def generate(**kwargs):
        if reserved:
            return [LessonSection(text="讲解内容")]
        await kwargs["section_finalized_callback"](1, "讲解内容")
        try:
            await asyncio.Event().wait()
        finally:
            agent_exited.set()

    monkeypatch.setattr(service, "stream_speech", tts)
    monkeypatch.setattr(service, "generate_lesson_script", generate)
    monkeypatch.setattr(service, "generate_reserved_lesson_script", generate)
    if reserved:
        reservation, _, _ = await reserve(seeded)
        lesson_scheduler._launch_generation(lesson.id, reservation.id)
    else:
        lesson_tasks.launch(lesson.id, service._prepare_lesson(lesson.id))
    await asyncio.wait_for(started.wait(), 5)
    await service.stop_lesson_preparation(user.id, lesson.id)
    assert exited.is_set()
    assert reserved or agent_exited.is_set()
    assert not (storage.base_path / f"{lesson.id}.mp3").exists()


@pytest.mark.asyncio
async def test_stop_waits_for_write_and_survives_request_disconnect(seeded):
    user, _, _, lesson, storage = seeded
    started, release, exited = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def delayed_write():
        started.set()
        await release.wait()
        await storage.upload(f"{lesson.id}.mp3", b"partial")

    async def work():
        try:
            await lesson_tasks.finish_write(delayed_write())
        finally:
            exited.set()

    lesson_tasks.launch(lesson.id, work())
    await started.wait()
    request = asyncio.create_task(service.stop_lesson_preparation(user.id, lesson.id))
    try:
        for _ in range(100):
            async with async_session_factory() as db:
                if (await db.get(EasyLesson, lesson.id)).status == "stopping":
                    break
            await asyncio.sleep(0.01)
        assert not request.done() and not exited.is_set()
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        async with async_session_factory() as db:
            assert await db.get(EasyLesson, lesson.id) is not None
            reservation = LessonReservation(
                user_id=user.id,
                outline_id=lesson.outline_id,
                kp_id=lesson.kp_id,
                scheduled_at=now(),
                start_generation_at=now(),
                lesson_id=lesson.id,
            )
            existing, needs_generation = await service.create_reserved_lesson(db, reservation)
            assert existing.id == lesson.id and existing.status == "stopping"
            assert not needs_generation
        release.set()
        result = await service.stop_lesson_preparation(user.id, lesson.id)
        assert result["status"] == "deleted" and exited.is_set()
        await asyncio.sleep(0.03)
        assert not (storage.base_path / f"{lesson.id}.mp3").exists()
    finally:
        release.set()
        await service.stop_lesson_preparation(user.id, lesson.id)


@pytest.mark.asyncio
async def test_completed_lessons_and_foreign_lessons_are_not_deleted(seeded):
    user, _, _, lesson, storage = seeded
    with pytest.raises(HTTPException) as error:
        await service.stop_lesson_preparation(uuid4(), lesson.id)
    assert error.value.status_code == 404
    reservation, _, _ = await reserve(seeded)
    with pytest.raises(HTTPException) as error:
        await service.stop_lesson_preparation(uuid4(), uuid4(), reservation.id)
    assert error.value.status_code == 404
    async with async_session_factory() as db:
        row = await db.get(EasyLesson, lesson.id)
        row.status = "ready"
        row.audio_completed_at = now()
        await db.commit()
    await storage.upload(f"{lesson.id}.mp3", b"complete")
    assert (await service.stop_lesson_preparation(user.id, lesson.id))["status"] == "ready"
    assert (storage.base_path / f"{lesson.id}.mp3").read_bytes() == b"complete"


@pytest.mark.asyncio
async def test_cleanup_failure_keeps_record_and_can_be_retried(seeded, monkeypatch):
    user, _, _, lesson, storage = seeded
    delete_file = storage.delete

    async def fail(_key):
        raise OSError("temporary storage failure")

    monkeypatch.setattr(storage, "delete", fail)
    with pytest.raises(OSError):
        await service.stop_lesson_preparation(user.id, lesson.id)
    async with async_session_factory() as db:
        assert (await db.get(EasyLesson, lesson.id)).status == "stopping"
    monkeypatch.setattr(storage, "delete", delete_file)
    await service.resume_stopping_lessons()
    assert (await service.stop_lesson_preparation(user.id, lesson.id))["status"] == "deleted"


@pytest.mark.asyncio
async def test_completion_cannot_overwrite_stop_marker(seeded, monkeypatch):
    user, _, _, lesson, _ = seeded
    entered = asyncio.Event()

    async def generate(**kwargs):
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # Model/transport may finish at the instant cancellation is delivered.
            return "刚好生成完成的文稿", 1

    monkeypatch.setattr(service, "generate_lesson_script", generate)
    lesson_tasks.launch(lesson.id, service._prepare_lesson(lesson.id))
    await asyncio.wait_for(entered.wait(), 5)
    assert (await service.stop_lesson_preparation(user.id, lesson.id))["status"] == "deleted"
    async with async_session_factory() as db:
        assert await db.get(EasyLesson, lesson.id) is None


@pytest.mark.asyncio
async def test_reservation_stop_follows_an_automatic_retry(seeded):
    user, outline, kp, old, _ = seeded
    reservation, rule, _ = await reserve(seeded)
    async with async_session_factory() as db:
        row = await db.get(LessonReservation, reservation.id)
        row.lesson_id = None
        await db.flush()
        await db.execute(delete(EasyLesson).where(EasyLesson.id == old.id))
        replacement = EasyLesson(
            id=uuid4(), user_id=user.id, outline_id=outline.id, kp_id=kp.id, status="preparing", lesson_date=today()
        )
        db.add(replacement)
        await db.flush()
        row.lesson_id = replacement.id
        await db.commit()
    started, exited = asyncio.Event(), asyncio.Event()

    async def work():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            exited.set()

    lesson_tasks.launch(replacement.id, work())
    await started.wait()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(
                f"/api/v1/easy-lessons/{old.id}/stop", json={"reservation_id": str(reservation.id)}
            )
        assert response.status_code == 200, response.text
        assert exited.is_set()
        assert str(replacement.id) in response.json()["lesson_ids"]
        async with async_session_factory() as db:
            assert await db.get(EasyLesson, replacement.id) is None
            assert await db.get(LessonReservation, reservation.id) is None
            assert (await db.get(LessonSchedule, rule.id)).enabled
    finally:
        await lesson_tasks.cancel_and_wait(replacement.id)
