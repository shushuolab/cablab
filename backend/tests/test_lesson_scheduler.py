"""轻松一课预定调度器测试。

通过 monkeypatch `_launch_generation` 记录调用而不真正跑生成流水线,
专注验证调度的认领 / 传播 / 清扫 / 错峰逻辑。

约定: 纯 async; 每个测试前清理数据, 测试后释放连接池 (asyncpg 约定)。
"""

from datetime import timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
from app.core.clock import now
from app.core.config import get_settings
from app.core.database import async_session_factory, engine
from app.models.easy_lesson import EasyLesson
from app.models.knowledge_point import KnowledgePoint
from app.models.lesson_reservation import LessonReservation
from app.models.outline import Outline
from app.models.user import User
from app.services import lesson_scheduler
from sqlalchemy import delete, select

_TEST_USERNAME = "lesson_sched_test_user"


async def _purge_users(usernames: list[str]) -> None:
    async with async_session_factory() as db:
        for username in usernames:
            user_result = await db.execute(select(User).where(User.username == username))
            user = user_result.scalar_one_or_none()
            if user is not None:
                await db.execute(delete(LessonReservation).where(LessonReservation.user_id == user.id))
                lesson_ids = select(EasyLesson.id).where(EasyLesson.user_id == user.id)
                await db.execute(delete(EasyLesson).where(EasyLesson.id.in_(lesson_ids)))
                outline_ids = select(Outline.id).where(Outline.user_id == user.id)
                await db.execute(delete(KnowledgePoint).where(KnowledgePoint.outline_id.in_(outline_ids)))
                await db.execute(delete(Outline).where(Outline.user_id == user.id))
                await db.execute(delete(User).where(User.id == user.id))
        await db.commit()


async def _purge_test_data() -> None:
    await _purge_users([_TEST_USERNAME])


@pytest_asyncio.fixture(autouse=True)
async def _clean():
    await _purge_test_data()
    yield
    await _purge_test_data()
    await engine.dispose()


@pytest_asyncio.fixture
async def seeded() -> dict:
    """创建测试用户 + 大纲 + 知识点。"""
    async with async_session_factory() as db:
        user = User(password_hash="disabled-test-account", id=uuid4(), username=_TEST_USERNAME, nickname="调度测试")
        db.add(user)
        await db.flush()
        outline = Outline(id=uuid4(), user_id=user.id, domain="调度测试领域")
        db.add(outline)
        await db.flush()
        kp = KnowledgePoint(
            id=uuid4(), outline_id=outline.id, title="调度知识点", description="描述", chapter_index=1, order_index=1
        )
        kp_b = KnowledgePoint(
            id=uuid4(), outline_id=outline.id, title="调度知识点B", description="描述", chapter_index=1, order_index=2
        )
        kp_c = KnowledgePoint(
            id=uuid4(), outline_id=outline.id, title="调度知识点C", description="描述", chapter_index=1, order_index=3
        )
        db.add_all([kp, kp_b, kp_c])
        await db.flush()
        await db.commit()
        return {"user": user, "outline": outline, "kp": kp, "kp_b": kp_b, "kp_c": kp_c}


@pytest.fixture
def launched(monkeypatch) -> list:
    """拦截生成任务启动, 记录 (lesson_id, reservation_id)。"""
    calls: list = []

    def _recorder(lesson_id, reservation_id) -> None:
        calls.append((lesson_id, reservation_id))

    monkeypatch.setattr(lesson_scheduler, "_launch_generation", _recorder)
    return calls


async def _add_reservation(seeded, *, status="pending", start_offset_minutes=-5, scheduled_offset_minutes=5, **kw):
    """直接插入一条预定记录 (精确控制时间字段)。"""
    current = now()
    async with async_session_factory() as db:
        r = LessonReservation(
            id=uuid4(),
            user_id=seeded["user"].id,
            outline_id=seeded["outline"].id,
            kp_id=seeded["kp"].id,
            scheduled_at=current + timedelta(minutes=scheduled_offset_minutes),
            start_generation_at=current + timedelta(minutes=start_offset_minutes),
            duration_minutes=kw.pop("duration_minutes", 15),
            status=status,
            **kw,
        )
        db.add(r)
        await db.flush()
        from app.services.lesson_operations import reserve_lesson

        await reserve_lesson(
            db, r.user_id, r.ai_trace_key, r.duration_minutes, r.presentation_mode, outline_id=r.outline_id
        )
        await db.commit()
        return r.id


async def _get_reservation(reservation_id):
    async with async_session_factory() as db:
        return await db.get(LessonReservation, reservation_id)


async def _add_lesson(seeded, status="preparing", lesson_date=None, kp_key="kp"):
    async with async_session_factory() as db:
        lesson = EasyLesson(
            id=uuid4(),
            user_id=seeded["user"].id,
            outline_id=seeded["outline"].id,
            kp_id=seeded[kp_key].id,
            status=status,
        )
        if lesson_date is not None:
            lesson.lesson_date = lesson_date
        db.add(lesson)
        await db.commit()
        return lesson.id


def _settings(**overrides):
    return get_settings().model_copy(update=overrides)


# ---------------------------------------------------------------------------
# 认领
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_claim_due_starts_generation(seeded, launched):
    """到期的 pending 预定被认领: 创建课堂、转 generating、启动生成。"""
    rid = await _add_reservation(seeded, start_offset_minutes=-5, scheduled_offset_minutes=5)

    await lesson_scheduler.tick()

    r = await _get_reservation(rid)
    assert r.status == "generating"
    assert r.attempts == 1
    assert r.lesson_id is not None
    assert len(launched) == 1
    assert launched[0] == (r.lesson_id, rid)

    # 课堂 lesson_date 应为收听时间对应的本地日期
    async with async_session_factory() as db:
        lesson = await db.get(EasyLesson, r.lesson_id)
        from app.core.clock import local_date_of

        assert lesson.lesson_date == local_date_of(r.scheduled_at)
        assert lesson.status == "preparing"


@pytest.mark.asyncio
async def test_claim_skips_not_due(seeded, launched):
    """未到启动时间的预定保持 pending。"""
    rid = await _add_reservation(seeded, start_offset_minutes=30, scheduled_offset_minutes=40)

    await lesson_scheduler.tick()

    r = await _get_reservation(rid)
    assert r.status == "pending"
    assert r.lesson_id is None
    assert launched == []


@pytest.mark.asyncio
async def test_claim_missed_deadline_fails(seeded, launched, monkeypatch):
    """错过收听时间且超出宽限期 -> failed。"""
    monkeypatch.setattr(lesson_scheduler, "get_settings", lambda: _settings(lesson_reservation_missed_grace_minutes=60))
    # scheduled_at 已过去 2 小时 (远超 60 分钟宽限)
    rid = await _add_reservation(seeded, start_offset_minutes=-130, scheduled_offset_minutes=-120)

    await lesson_scheduler.tick()

    r = await _get_reservation(rid)
    assert r.status == "failed"
    assert r.fail_reason == "已错过预定时间"
    assert launched == []


@pytest.mark.asyncio
async def test_new_paid_intent_does_not_reuse_unrelated_ready_lesson(seeded, launched):
    ready_id = await _add_lesson(seeded, status="ready")
    rid = await _add_reservation(seeded)
    await lesson_scheduler.tick()
    row = await _get_reservation(rid)
    assert row.status == "generating" and row.lesson_id != ready_id
    assert len(launched) == 1


@pytest.mark.asyncio
async def test_other_courses_today_do_not_block_an_accepted_intent(seeded, launched):
    await _add_lesson(seeded, status="ready", kp_key="kp_b")
    await _add_lesson(seeded, status="ready", kp_key="kp_c")
    rid = await _add_reservation(seeded)
    await lesson_scheduler.tick()
    assert (await _get_reservation(rid)).status == "generating"
    assert len(launched) == 1


@pytest.mark.asyncio
async def test_claim_excludes_itself_from_count(seeded, launched):
    """认领时预约自身不计入上限 (当日恰有 1 个他课堂时仍可认领)。"""
    from app.core.clock import local_date_of

    scheduled = now() + timedelta(minutes=5)
    lesson_date = local_date_of(scheduled)
    await _add_lesson(seeded, status="ready", lesson_date=lesson_date, kp_key="kp_b")

    rid = await _add_reservation(seeded, start_offset_minutes=-5, scheduled_offset_minutes=5)

    await lesson_scheduler.tick()

    r = await _get_reservation(rid)
    assert r.status == "generating"
    assert r.lesson_id is not None
    assert len(launched) == 1


# ---------------------------------------------------------------------------
# 传播
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_propagate_lesson_ready(seeded, launched):
    lesson_id = await _add_lesson(seeded, status="ready")
    rid = await _add_reservation(seeded, status="generating", lesson_id=lesson_id)

    await lesson_scheduler.tick()

    r = await _get_reservation(rid)
    assert r.status == "ready"


@pytest.mark.asyncio
async def test_propagate_lesson_failed_when_retry_infeasible(seeded, launched):
    """课堂失败且剩余提前量不足重试余量 -> failed, 不重试。"""
    lesson_id = await _add_lesson(seeded, status="failed")
    # 只剩 1 分钟, 远小于默认 5 分钟的重试余量
    rid = await _add_reservation(seeded, status="generating", lesson_id=lesson_id, scheduled_offset_minutes=1)

    await lesson_scheduler.tick()

    r = await _get_reservation(rid)
    assert r.status == "failed"
    assert r.fail_reason == "课堂未完成，可重新制作"
    assert launched == []


@pytest.mark.asyncio
async def test_propagate_failed_attempts_exhausted(seeded, launched):
    """时间充裕但重试额度已用尽 -> failed。"""
    lesson_id = await _add_lesson(seeded, status="failed")
    rid = await _add_reservation(
        seeded, status="generating", attempts=2, lesson_id=lesson_id, scheduled_offset_minutes=60
    )

    await lesson_scheduler.tick()

    r = await _get_reservation(rid)
    assert r.status == "failed"
    assert r.fail_reason == "课堂未完成，可重新制作"
    assert launched == []


@pytest.mark.asyncio
async def test_failed_lesson_releases_hold_without_automatic_second_generation(seeded, launched):
    from app.models.generation import GenerationOperation

    lesson_id = await _add_lesson(seeded, status="failed")
    rid = await _add_reservation(
        seeded, status="generating", attempts=1, lesson_id=lesson_id, scheduled_offset_minutes=60
    )
    await lesson_scheduler.tick()
    row = await _get_reservation(rid)
    assert row.status == "failed" and row.lesson_id == lesson_id and row.attempts == 1
    assert launched == []
    async with async_session_factory() as db:
        operations = list(
            await db.scalars(select(GenerationOperation).where(GenerationOperation.user_id == row.user_id))
        )
        assert operations and all(operation.status == "released" for operation in operations)


# ---------------------------------------------------------------------------
# 清扫 (禁用认领阶段, 隔离清扫转移逻辑; 认领由上面用例覆盖)
# ---------------------------------------------------------------------------


@pytest.fixture
def no_claim(monkeypatch):
    async def _noop(db):
        return None

    monkeypatch.setattr(lesson_scheduler, "_claim_due", _noop)


@pytest.mark.asyncio
async def test_orphan_refunds_once_and_does_not_restart(seeded, launched, no_claim):
    rid = await _add_reservation(seeded, status="generating", attempts=1)
    await lesson_scheduler.tick()
    assert (await _get_reservation(rid)).status == "failed"
    assert launched == []


@pytest.mark.asyncio
async def test_stale_job_refunds_and_marks_artifact_failed(seeded, launched, monkeypatch, no_claim):
    monkeypatch.setattr(
        lesson_scheduler, "get_settings", lambda: _settings(lesson_reservation_stale_generating_minutes=0)
    )
    lesson_id = await _add_lesson(seeded, status="preparing")
    rid = await _add_reservation(
        seeded, status="generating", attempts=1, lesson_id=lesson_id, scheduled_offset_minutes=60
    )
    await lesson_scheduler.tick()
    row = await _get_reservation(rid)
    assert row.status == "failed" and row.lesson_id == lesson_id
    async with async_session_factory() as db:
        assert (await db.get(EasyLesson, lesson_id)).status == "failed"


@pytest.mark.asyncio
async def test_sweep_stale_fails_when_attempts_exhausted(seeded, launched, monkeypatch, no_claim):
    """卡死且已重试过 -> failed。"""
    monkeypatch.setattr(
        lesson_scheduler, "get_settings", lambda: _settings(lesson_reservation_stale_generating_minutes=0)
    )
    lesson_id = await _add_lesson(seeded, status="preparing")
    rid = await _add_reservation(
        seeded, status="generating", attempts=2, lesson_id=lesson_id, scheduled_offset_minutes=60
    )

    await lesson_scheduler.tick()

    r = await _get_reservation(rid)
    assert r.status == "failed"
    assert r.fail_reason == "制作已中断，可以重新制作"


# ---------------------------------------------------------------------------
# 并发守卫
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_another_generating_reservation_does_not_block_user(seeded, launched):
    """同一用户已有生成中的课堂时，其他到期预约仍会启动。"""
    # 第一条已在生成
    lesson_id = await _add_lesson(seeded, status="preparing")
    await _add_reservation(seeded, status="generating", lesson_id=lesson_id)
    # 同知识点、同一天的另一条制作意图仍应独立执行。
    rid2 = await _add_reservation(seeded, status="pending", start_offset_minutes=-5, scheduled_offset_minutes=5)

    await lesson_scheduler.tick()

    r2 = await _get_reservation(rid2)
    assert r2.status == "generating"
    assert len(launched) == 1


@pytest.mark.asyncio
async def test_claim_multiple_due_in_one_tick(launched):
    """同一轮认领多个到期预定 (不同用户), 验证循环内提交不会触发对象过期问题。"""
    users_data = []
    try:
        async with async_session_factory() as db:
            for i in range(2):
                user = User(
                    password_hash="disabled-test-account",
                    id=uuid4(),
                    username=f"{_TEST_USERNAME}_multi_{i}",
                    nickname=f"多认领{i}",
                )
                db.add(user)
                await db.flush()
                outline = Outline(id=uuid4(), user_id=user.id, domain=f"多认领领域{i}")
                db.add(outline)
                await db.flush()
                kp = KnowledgePoint(
                    id=uuid4(),
                    outline_id=outline.id,
                    title=f"多认领知识点{i}",
                    description="描述",
                    chapter_index=1,
                    order_index=1,
                )
                db.add(kp)
                await db.flush()
                reservation = LessonReservation(
                    id=uuid4(),
                    user_id=user.id,
                    outline_id=outline.id,
                    kp_id=kp.id,
                    scheduled_at=now() + timedelta(minutes=5),
                    start_generation_at=now() - timedelta(minutes=5),
                    duration_minutes=15,
                    status="pending",
                )
                db.add(reservation)
                await db.flush()
                from app.services.lesson_operations import reserve_lesson

                await reserve_lesson(
                    db,
                    user.id,
                    reservation.ai_trace_key,
                    reservation.duration_minutes,
                    reservation.presentation_mode,
                    outline_id=outline.id,
                )
                users_data.append((user.username, reservation.id))
            await db.commit()

        await lesson_scheduler.tick()

        # 两条均被认领并启动生成
        assert len(launched) == 2
        for _, rid in users_data:
            r = await _get_reservation(rid)
            assert r.status == "generating"
            assert r.lesson_id is not None
    finally:
        await _purge_users([username for username, _ in users_data])


# ---------------------------------------------------------------------------
# 准备时间更新（隔离其他阶段）
# ---------------------------------------------------------------------------


@pytest.fixture
def only_preparation_refresh(monkeypatch):
    """隔离准备时间更新：禁用传播、清扫和认领。"""

    async def _noop(db):
        return None

    monkeypatch.setattr(lesson_scheduler, "_propagate_lesson_states", _noop)
    monkeypatch.setattr(lesson_scheduler, "_sweep_stale_generating", _noop)
    monkeypatch.setattr(lesson_scheduler, "_claim_due", _noop)


async def _add_burst(seeded, count, *, scheduled_offset_minutes, status="pending", attempts=0, created_at_base=None):
    """逐条 (各自事务) 插入 count 条同规范到期桶的预约。

    start_generation_at 与创建逻辑一致 (scheduled_at - lead); created_at 显式
    递增 (秒级), 保证组内 FIFO 排序稳定, 不依赖数据库时钟精度。
    created_at_base 仅影响 created_at, 不影响 scheduled_at。
    """
    base = now()
    created_base = base if created_at_base is None else created_at_base
    lead = timedelta(minutes=20)
    scheduled = base + timedelta(minutes=scheduled_offset_minutes)
    ids = []
    for i in range(count):
        async with async_session_factory() as db:
            r = LessonReservation(
                id=uuid4(),
                user_id=seeded["user"].id,
                outline_id=seeded["outline"].id,
                kp_id=seeded["kp"].id,
                scheduled_at=scheduled,
                start_generation_at=scheduled - lead,
                duration_minutes=15,
                status=status,
                attempts=attempts,
                created_at=created_base + timedelta(seconds=i),
            )
            db.add(r)
            await db.commit()
            ids.append(r.id)
    return ids


async def _get_all(ids) -> dict:
    async with async_session_factory() as db:
        result = await db.execute(select(LessonReservation).where(LessonReservation.id.in_(ids)))
        return {r.id: r for r in result.scalars().all()}


def _snapshot(rs: dict) -> dict:
    return {rid: (r.start_generation_at, r.updated_at) for rid, r in rs.items()}


def _canonical(r, lead_minutes=20):
    """预约的规范到期时间 (创建时写入的 start_generation_at)。"""
    return r.scheduled_at - timedelta(minutes=lead_minutes)


def _anchor(r, lead_minutes=20):
    """规范到期时间的分钟桶 (错峰锚点)。"""
    return _canonical(r, lead_minutes).replace(second=0, microsecond=0)


@pytest.mark.asyncio
@pytest.mark.parametrize("duration,lead", [(5, 20), (10, 30), (15, 45)])
async def test_pending_illustrated_booking_moves_to_its_own_preparation_window(
    seeded, only_preparation_refresh, duration, lead
):
    rid = await _add_reservation(
        seeded,
        start_offset_minutes=50,
        scheduled_offset_minutes=60,
        duration_minutes=duration,
        presentation_mode="illustrated",
    )
    await lesson_scheduler.tick()
    row = (await _get_all([rid]))[rid]
    assert row.start_generation_at == row.scheduled_at - timedelta(minutes=lead)
    first = (row.start_generation_at, row.updated_at)
    await lesson_scheduler.tick()
    row = (await _get_all([rid]))[rid]
    assert (row.start_generation_at, row.updated_at) == first


@pytest.mark.asyncio
async def test_simultaneous_reservations_keep_their_preparation_time(seeded, only_preparation_refresh):
    ids = await _add_burst(seeded, 12, scheduled_offset_minutes=70)
    before = await _get_all(ids)
    await lesson_scheduler.tick()
    after = await _get_all(ids)
    assert _snapshot(after) == _snapshot(before)


@pytest.mark.asyncio
async def test_all_due_reservations_for_one_user_start_together(seeded, launched):
    ids = []
    for _ in range(12):
        ids.append(await _add_reservation(seeded))
    await lesson_scheduler.tick()
    assert len(launched) == 12
    assert all(row.status == "generating" for row in (await _get_all(ids)).values())
