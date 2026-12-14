"""每日安排冻结、历史题量分配、并发及升级兼容, 不调用 AI。"""

import asyncio
from collections import Counter
from datetime import timedelta

import pytest
import pytest_asyncio
from app.core.database import async_session_factory, engine
from app.models.response import Response
from app.models.session import Session
from app.services.daily_schedule import ensure_daily_schedule, scheduled_question_count
from app.services.plan_service import get_daily_queue, reduce_daily_queue
from app.services.session_service import create_session
from sqlalchemy import inspect, select, update

from tests.clock_fixture import set_test_time
from tests.test_daily_pacing_bands import _pin, _seed, _seed_answer, _seed_sched, _wipe

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture(autouse=True)
async def _dispose_pool():
    yield
    await engine.dispose()


async def test_home_freezes_allocation_classification_and_pace_until_tomorrow():
    async with async_session_factory() as db:
        _, outline, plan, kps = await _seed(db, n_kps=3, daily_minutes=10)
        try:
            moment = _pin()
            preview = await get_daily_queue(db, plan.id, plan.user_id)
            await db.commit()
            snapshot = dict(plan.daily_schedule)
            assert preview["total"] == plan.daily_target_questions == 6
            assert Counter(snapshot["queue"]) == {str(k.id): 2 for k in kps}
            assert all(item["is_new"] for item in preview["queue"])

            # 访问后设置和排期改变, 当天展示和创建会话仍然取保存的安排。
            plan.pace_seconds_ewma = 300
            plan.new_review_ratio = {"new": 0.0, "review": 1.0}
            await _seed_sched(db, outline, kps[0], plan.user_id, next_review_at=moment)
            repeated = await get_daily_queue(db, plan.id, plan.user_id)
            assert repeated == preview
            session = await create_session(db, plan.user_id, plan.id)
            assert session.kp_queue == snapshot["queue"]
            await db.commit()

            # 模拟真实进度记录; 今日答错只消费一个槽位, 不改变安排。
            extra = await _seed_answer(db, plan, kps[0], answered_at=moment, correct=False)
            extra.status = "completed"
            session.current_index = 1
            await db.commit()
            after = await get_daily_queue(db, plan.id, plan.user_id)
            assert [item["kp_id"] for item in after["queue"]] == snapshot["queue"][1:]
            assert all(item["is_new"] for item in after["queue"])
            assert plan.daily_schedule == snapshot
            assert await scheduled_question_count(db, plan) == 6
            await db.commit()

            set_test_time(moment + timedelta(days=1))
            tomorrow = await ensure_daily_schedule(db, plan)
            assert tomorrow["date"] != snapshot["date"]
            assert plan.daily_target_questions == 2  # 新配速只影响明天
            assert tomorrow["pace"] == 300
            assert len(tomorrow["queue"]) <= 2
            await db.commit()
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


@pytest.mark.parametrize("first_count", [2, 8])
async def test_selected_first_count_survives_delayed_start_and_only_applies_first_day(first_count):
    async with async_session_factory() as db:
        _, outline, plan, _ = await _seed(db, n_kps=5, daily_minutes=10)
        try:
            moment = _pin()
            plan.initial_question_count = first_count
            await db.commit()
            # 创建目标后隔天才开始, 仍然尊重首次设置(默认题量本应是 6)。
            set_test_time(moment + timedelta(days=1))
            schedule = await ensure_daily_schedule(db, plan)
            assert len(schedule["queue"]) == plan.daily_target_questions == first_count
            await db.commit()
            session = await create_session(db, plan.user_id, plan.id)
            assert len(session.kp_queue) == first_count
            plan.pace_seconds_ewma = 150
            await db.commit()
            assert await ensure_daily_schedule(db, plan) == schedule
            set_test_time(moment + timedelta(days=2))
            next_day = await ensure_daily_schedule(db, plan)
            assert len(next_day["queue"]) == plan.daily_target_questions == 4
            await db.commit()
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_historical_weakness_allocates_repeats_before_any_answer_today():
    async with async_session_factory() as db:
        _, outline, plan, kps = await _seed(db, n_kps=3, daily_minutes=18)
        try:
            moment = _pin()
            weak, strong, new = kps
            for kp, correct in [(weak, False), (strong, True)]:
                old = await _seed_answer(db, plan, kp, answered_at=moment - timedelta(days=1), correct=correct)
                old.status = "completed"
                await _seed_sched(db, outline, kp, plan.user_id, next_review_at=moment)
            preview = await get_daily_queue(db, plan.id, plan.user_id)
            await db.commit()
            counts = Counter(item["kp_id"] for item in preview["queue"])
            assert counts == {str(weak.id): 3, str(strong.id): 1, str(new.id): 2}
            assert plan.daily_target_questions == 10  # 题数上限与实际容量分开
            assert await scheduled_question_count(db, plan) == preview["total"] == 6
            assert sum(item["is_new"] for item in preview["queue"]) == 2
            assert preview["queue"][0]["kp_id"] == str(weak.id)
            await db.commit()
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_concurrent_first_load_and_direct_start_share_one_schedule():
    async with async_session_factory() as db:
        _, outline, plan, _ = await _seed(db, n_kps=5, daily_minutes=10)
    try:
        _pin()

        async def load(start=False):
            async with async_session_factory() as db:
                if start:
                    session = await create_session(db, plan.user_id, plan.id)
                    queue = session.kp_queue
                else:
                    result = await get_daily_queue(db, plan.id, plan.user_id)
                    queue = [item["kp_id"] for item in result["queue"]]
                await db.commit()
                return queue

        results = await asyncio.gather(load(), load(), load(True), return_exceptions=True)
        assert not any(isinstance(result, BaseException) for result in results), repr(results)
        a, b, c = results
        assert a == b == c
        async with async_session_factory() as db:
            sessions = (await db.execute(select(Session).where(Session.plan_id == plan.id))).scalars().all()
            assert len(sessions) == 1
    finally:
        await _wipe(outline.id)


async def test_reduction_updates_saved_total_and_never_refills():
    async with async_session_factory() as db:
        _, outline, plan, _ = await _seed(db, n_kps=3, daily_minutes=10)
        try:
            _pin()
            await get_daily_queue(db, plan.id, plan.user_id)
            session = await create_session(db, plan.user_id, plan.id)
            await db.commit()
            await reduce_daily_queue(db, plan.id, plan.user_id, reduce_by=2)
            assert len(session.kp_queue) == await scheduled_question_count(db, plan) == 4
            preview = await get_daily_queue(db, plan.id, plan.user_id)
            assert preview["total"] == 4
            assert [item["kp_id"] for item in preview["queue"]] == session.kp_queue
            await db.commit()
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_upgrade_preserves_finished_day_without_adding_questions():
    async with async_session_factory() as db:
        _, outline, plan, kps = await _seed(db, n_kps=3, daily_minutes=10)
        try:
            moment = _pin()
            await _seed_answer(db, plan, kps[0], answered_at=moment)
            await db.execute(update(Session).where(Session.plan_id == plan.id).values(status="completed"))
            preview = await get_daily_queue(db, plan.id, plan.user_id)
            assert preview["total"] == 0
            assert await scheduled_question_count(db, plan) == 1
            with pytest.raises(ValueError, match="今日学习目标已完成"):
                await create_session(db, plan.user_id, plan.id)
            await db.commit()
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_skipped_slots_remain_scheduled_after_partial_completion():
    async with async_session_factory() as db:
        _, outline, plan, kps = await _seed(db, n_kps=3, daily_minutes=10)
        try:
            moment = _pin()
            await get_daily_queue(db, plan.id, plan.user_id)
            session = await create_session(db, plan.user_id, plan.id)
            queue = list(session.kp_queue)
            index = next(i for i, kid in enumerate(queue) if kid != queue[0])
            kp = next(k for k in kps if str(k.id) == queue[index])
            extra = await _seed_answer(db, plan, kp, answered_at=moment)
            response = (await db.execute(select(Response).where(Response.session_id == extra.id))).scalar_one()
            response.session_id = session.id
            extra.status = "completed"
            session.question_slots = {str(index): str(response.question_id)}
            session.current_index = len(queue) - 1
            session.completed_count = 1
            await db.commit()
            preview = await get_daily_queue(db, plan.id, plan.user_id)
            expected = queue[:index] + queue[index + 1 :]
            assert [item["kp_id"] for item in preview["queue"]] == expected

            session.status = "completed"
            await db.commit()
            after = await get_daily_queue(db, plan.id, plan.user_id)
            assert [item["kp_id"] for item in after["queue"]] == expected
            assert after["queue"][0]["kp_id"] == queue[0]
            continued = await create_session(db, plan.user_id, plan.id)
            assert continued.kp_queue == expected
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])
