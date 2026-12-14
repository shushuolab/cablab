"""daily pacing 会话生命周期 DB 级测试: 目标判定与停机 / create_session 归档与复用
/ budget_flexible_from 落库 / get_daily_queue 三分支 / reduce_daily_queue 尾裁语义。

全部自播自清(共享库惯例), 直调服务函数, 不打 AI/API (HTTP 面见 test_daily_pacing_api.py)。
时钟钉在本地 12:00 消除时段抖动; 跨天场景用 set_test_time。
"""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from app.core.clock import now as clock_now
from app.core.config import get_settings
from app.core.database import async_session_factory, engine
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.question import Question
from app.models.response import Response
from app.models.review_schedule import ReviewSchedule
from app.models.session import Session
from app.models.user import User
from app.services import kp_scheduler, plan_service
from app.services.session_service import _is_daily_target_met, create_session
from sqlalchemy import delete, func, inspect, select, update

from tests.clock_fixture import set_test_time

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture(autouse=True)
async def _dispose_pool():
    yield
    await engine.dispose()


def _pin(offset_days: int = 0, hour: int = 12):
    """把测试时钟钉在 (真实今天+offset_days) 的本地 hour:00。

    基准必须用真实时间 datetime.now(UTC) 而非 clock_now() — 后者在测试时钟已设置时
    返回模拟时间, 连续 _pin 会把"今天"钉到上一条模拟日上去。
    """
    tz = ZoneInfo(get_settings().default_timezone)
    t = datetime.now(UTC).astimezone(tz).replace(hour=hour, minute=0, second=0, microsecond=0)
    t += timedelta(days=offset_days)
    set_test_time(t)
    return t


async def _alice(db) -> User:
    return (await db.execute(select(User).where(User.username == "alice"))).scalars().one()


async def _seed(db, *, n_kps: int, daily_minutes: int = 30):
    alice = await _alice(db)
    suffix = uuid4().hex[:6]
    outline = Outline(
        id=uuid4(),
        user_id=alice.id,
        domain=f"psess{suffix}",
        depth_type="basic",
        chapters_json=[],
        status="active",
        is_locked=True,
    )
    db.add(outline)
    await db.flush()
    kps: list[KnowledgePoint] = []
    for i in range(n_kps):
        kp = KnowledgePoint(
            id=uuid4(), outline_id=outline.id, chapter_index=0, title=f"KP{i}-{suffix}", description="d", order_index=i
        )
        db.add(kp)
        await db.flush()
        kps.append(kp)
    plan = Plan(
        id=uuid4(),
        outline_id=outline.id,
        user_id=alice.id,
        daily_minutes=daily_minutes,
        total_questions=10,
        question_strategy={},
        status="active",
        new_review_ratio={"new": 0.6, "review": 0.4},
    )
    db.add(plan)
    await db.commit()
    return alice, outline, plan, kps


async def _wipe(outline_id: UUID):
    async with async_session_factory() as db:
        q_ids = select(Question.id).where(Question.outline_id == outline_id)
        sess_ids = select(Session.id).where(Session.plan_id.in_(select(Plan.id).where(Plan.outline_id == outline_id)))
        await db.execute(delete(Response).where(Response.question_id.in_(q_ids)))
        await db.execute(delete(Response).where(Response.session_id.in_(sess_ids)))
        await db.execute(
            update(Session)
            .where(Session.id.in_(sess_ids))
            .values(current_question_id=None, pre_generated_question_id=None)
        )
        await db.execute(delete(Session).where(Session.id.in_(sess_ids)))
        await db.execute(delete(Question).where(Question.outline_id == outline_id))
        await db.execute(delete(ReviewSchedule).where(ReviewSchedule.outline_id == outline_id))
        await db.execute(delete(Plan).where(Plan.outline_id == outline_id))
        await db.execute(delete(KnowledgePoint).where(KnowledgePoint.outline_id == outline_id))
        await db.execute(delete(Outline).where(Outline.id == outline_id))
        await db.commit()


async def _seed_answer(db, plan, kp, *, engagement=None, correct=True, mastery=None, sess_status="completed"):
    """播一条今日作答; 会话默认 completed (本轮已结算, 不触发 create_session 复用)。"""
    sess = Session(
        id=uuid4(),
        plan_id=plan.id,
        user_id=plan.user_id,
        status=sess_status,
        type="normal",
        kp_queue=[str(kp.id)],
        current_index=1,
        completed_count=1,
    )
    db.add(sess)
    await db.flush()
    q = Question(
        id=uuid4(),
        outline_id=kp.outline_id,
        kp_id=kp.id,
        content_json={"stem": "s", "options": [], "correct_answer": "A"},
        type="choice_single",
        standard_answer="A",
    )
    db.add(q)
    await db.flush()
    score = mastery if mastery is not None else (80.0 if correct else 30.0)
    db.add(
        Response(
            id=uuid4(),
            question_id=q.id,
            session_id=sess.id,
            user_answer="A",
            final_verdict="ai_correct" if correct else "ai_incorrect",
            mastery_score=score,
            answered_at=clock_now(),
            engagement_seconds=engagement,
        )
    )
    await db.commit()
    return sess


async def _seed_sched(db, outline, kp, user_id, *, next_review_at):
    db.add(
        ReviewSchedule(
            id=uuid4(),
            outline_id=outline.id,
            kp_id=kp.id,
            user_id=user_id,
            next_review_at=next_review_at,
            interval_days=1,
            completed_count=0,
            status="pending",
        )
    )
    await db.commit()


async def _mk_session(db, plan, kp_queue, *, current_index=0, status="in_progress", started_at=None) -> Session:
    sess = Session(
        id=uuid4(),
        plan_id=plan.id,
        user_id=plan.user_id,
        status=status,
        type="normal",
        kp_queue=[str(k) for k in kp_queue],
        current_index=current_index,
    )
    if started_at is not None:
        sess.started_at = started_at
    db.add(sess)
    await db.flush()
    return sess


# ---------------------------------------------------------------------------
# 目标判定: _is_daily_target_met 双分支 + create_session 停机/保底放行
# ---------------------------------------------------------------------------


async def test_target_met_false_while_remaining():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_kps=3, daily_minutes=3)  # N=2
        try:
            _pin()
            # 新日先冻结完整安排, 随后完成其中一题。
            await plan_service.get_daily_queue(db, plan.id, plan.user_id)
            await db.commit()
            await _seed_answer(db, plan, kps[0], engagement=60.0)
            assert await kp_scheduler.remaining_today(db, plan) == 1
            await db.commit()
            assert await _is_daily_target_met(db, plan.user_id, plan) is False
            await db.commit()
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_target_met_remains_true_with_backlog():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_kps=3, daily_minutes=1)  # N=1
        try:
            t = _pin()
            await _seed_answer(db, plan, kps[0], engagement=60.0)  # 答满 N
            assert await _is_daily_target_met(db, plan.user_id, plan) is True
            await db.commit()
            # 到期积压不再强迫用户突破当日目标。
            await _seed_sched(db, outline, kps[1], plan.user_id, next_review_at=t + timedelta(hours=1))
            assert await _is_daily_target_met(db, plan.user_id, plan) is True
            await db.commit()
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_create_session_value_error_when_target_met():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_kps=3, daily_minutes=1)  # N=1
        try:
            _pin()
            await _seed_answer(db, plan, kps[0], engagement=60.0)
            with pytest.raises(ValueError, match="今日学习目标已完成"):
                await create_session(db, plan.user_id, plan.id)
            await db.commit()
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_create_session_does_not_force_backlog_after_daily_target():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_kps=3, daily_minutes=1)  # N=1
        try:
            t = _pin()
            await _seed_answer(db, plan, kps[0], engagement=60.0)  # 答满 N → remaining=0
            await _seed_sched(db, outline, kps[1], plan.user_id, next_review_at=t + timedelta(hours=1))  # due 债
            with pytest.raises(ValueError, match="今日学习目标已完成"):
                await create_session(db, plan.user_id, plan.id)
            await db.rollback()
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


# ---------------------------------------------------------------------------
# 生命周期: flexible_from 落库 / 昨日归档 carry-over / 今日复用 / 并发收敛
# ---------------------------------------------------------------------------


async def test_budget_flexible_from_persisted():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_kps=4, daily_minutes=5)  # N=round(300/105)=3
        try:
            t = _pin()
            await _seed_sched(db, outline, kps[0], plan.user_id, next_review_at=t + timedelta(hours=1))
            session = await create_session(db, plan.user_id, plan.id)
            await db.commit()
            fresh = (await db.execute(select(Session).where(Session.id == session.id))).scalar_one()
            assert fresh.budget_flexible_from == 1  # 1 due 保底 + 2 new 柔性
            assert fresh.kp_queue[0] == str(kps[0].id)
            assert len(fresh.kp_queue) == 3
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_yesterday_session_archived_and_carried_over():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_kps=3, daily_minutes=5)  # N=3
        try:
            _pin(offset_days=-1)  # 昨日 12:00
            old = await create_session(db, plan.user_id, plan.id)
            assert old.kp_queue == [str(k.id) for k in kps]  # 昨日队列 3 新 KP
            old.current_index = 1  # 答完 1 题
            await db.commit()

            _pin(offset_days=0)  # 今日 12:00
            new = await create_session(db, plan.user_id, plan.id)
            await db.commit()
            assert new.id != old.id
            await db.refresh(old)
            assert old.status == "completed"  # 昨日会话归档
            assert old.ended_at is not None
            # carry 保序打头, 柔性段补 1 个新 KP (今日 N=3, 保底段 2)
            assert new.kp_queue[:2] == [str(kps[1].id), str(kps[2].id)]
            assert len(new.kp_queue) == 3
            assert new.kp_queue[2] == str(kps[0].id)
            assert new.budget_flexible_from == 2
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_today_session_reused():
    async with async_session_factory() as db:
        _alice, outline, plan, _kps = await _seed(db, n_kps=3, daily_minutes=5)
        try:
            _pin()
            s1 = await create_session(db, plan.user_id, plan.id)
            await db.commit()
            s2 = await create_session(db, plan.user_id, plan.id)
            await db.commit()
            assert s2.id == s1.id  # 今日会话直接复用, 不重建队列
            count = (
                await db.execute(
                    select(func.count(Session.id)).where(Session.plan_id == plan.id, Session.status == "in_progress")
                )
            ).scalar()
            assert count == 1
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_concurrent_create_converges_to_single_session():
    """并发创建经 plan 行锁 (with_for_update) 串行化: 后到者复用先到者的会话。"""
    async with async_session_factory() as db:
        _alice, outline, plan, _kps = await _seed(db, n_kps=3, daily_minutes=5)
        plan_id, user_id = plan.id, plan.user_id
    try:
        _pin()

        async def _create_and_commit():
            async with async_session_factory() as own:
                sess = await create_session(own, user_id, plan_id)
                sid = sess.id
                await own.commit()  # 释放 plan 行锁, 让并发方通过
                return sid

        async with asyncio.timeout(20):
            id_a, id_b = await asyncio.gather(_create_and_commit(), _create_and_commit())
        assert id_a == id_b
        async with async_session_factory() as db2:
            count = (
                await db2.execute(
                    select(func.count(Session.id)).where(Session.plan_id == plan_id, Session.status == "in_progress")
                )
            ).scalar()
            assert count == 1
    finally:
        await _wipe(inspect(outline).identity[0])


# ---------------------------------------------------------------------------
# get_daily_queue: 三分支 + 字段口径
# ---------------------------------------------------------------------------


async def test_daily_queue_active_session_slice():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_kps=3, daily_minutes=5)  # N=3
        try:
            _pin()
            session = await create_session(db, plan.user_id, plan.id)
            await db.commit()
            session.current_index = 1  # 答完 1 题
            await db.commit()
            result = await plan_service.get_daily_queue(db, plan.id, plan.user_id)
            await db.commit()
            assert result["total"] == 2
            assert [it["kp_id"] for it in result["queue"]] == [str(kps[1].id), str(kps[2].id)]
            for it, kp in zip(result["queue"], kps[1:], strict=True):
                assert it["title"] == kp.title
                assert it["chapter_index"] == 0
                assert it["is_new"] is True  # 无 ReviewSchedule → 新学
                assert "mastery_tag" in it
            assert result["remaining_minutes"] == 5  # 无作答记账 → 预算未耗
            assert result["estimated_minutes"] == 4  # round(2*105/60)=round(3.5)=4 (银行家舍入)
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_daily_queue_yesterday_simulates_no_archive():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_kps=3, daily_minutes=5)  # N=3
        try:
            _pin(offset_days=-1)
            old = await create_session(db, plan.user_id, plan.id)
            await db.commit()
            old.current_index = 1
            await db.commit()

            _pin(offset_days=0)
            result = await plan_service.get_daily_queue(db, plan.id, plan.user_id)
            await db.commit()
            # 昨日遗留 → 模拟 carry_over 重建预览 (与今日实际 create 的结果一致)
            assert [it["kp_id"] for it in result["queue"]][:2] == [str(kps[1].id), str(kps[2].id)]
            assert result["total"] == 3
            await db.refresh(old)
            assert old.status == "in_progress"  # 预览不归档旧会话
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_daily_queue_no_session_preview_and_minutes():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_kps=4, daily_minutes=5)  # N=3
        try:
            _pin()
            result = await plan_service.get_daily_queue(db, plan.id, plan.user_id)
            await db.commit()
            assert result["total"] == 3  # 与 _build_kp_queue 等价 (4 新 KP 取 3)
            assert [it["kp_id"] for it in result["queue"]] == [str(k.id) for k in kps[:3]]
            assert all(it["is_new"] for it in result["queue"])
            assert result["remaining_minutes"] == 5
            assert result["estimated_minutes"] == 5  # round(3*105/60)=round(5.25)=5
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_daily_queue_remaining_minutes_zero_with_debt():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_kps=2, daily_minutes=1)  # N=1, 预算 60s
        try:
            t = _pin()
            await _seed_answer(db, plan, kps[0], engagement=500.0)  # 远超预算
            await _seed_sched(db, outline, kps[1], plan.user_id, next_review_at=t + timedelta(hours=1))
            result = await plan_service.get_daily_queue(db, plan.id, plan.user_id)
            await db.commit()
            assert result["remaining_minutes"] == 0  # 预算耗尽
            assert result["total"] == 0  # 当日目标耗尽, 剩余复习留待后续安排
            assert result["queue"] == []
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_daily_queue_validation_errors():
    async with async_session_factory() as db:
        alice, outline, plan, _kps = await _seed(db, n_kps=1, daily_minutes=5)
        bob = (await db.execute(select(User).where(User.username == "bob"))).scalars().one()
        try:
            _pin()
            with pytest.raises(ValueError, match="计划不存在"):
                await plan_service.get_daily_queue(db, uuid4(), alice.id)
            with pytest.raises(ValueError, match="无权访问"):
                await plan_service.get_daily_queue(db, plan.id, bob.id)
            plan.status = "paused"
            await db.commit()
            with pytest.raises(ValueError, match="计划未激活"):
                await plan_service.get_daily_queue(db, plan.id, alice.id)
            await db.commit()
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


# ---------------------------------------------------------------------------
# reduce_daily_queue: 纯尾裁语义 (缺陷②: docstring 与实现不符, 断言实现)
# ---------------------------------------------------------------------------


async def test_reduce_tail_cut_semantics():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_kps=5, daily_minutes=30)
        try:
            _pin()
            session = await _mk_session(db, plan, [k.id for k in kps], current_index=1)
            await db.commit()
            result = await plan_service.reduce_daily_queue(db, plan.id, plan.user_id, reduce_by=3)
            await db.commit()
            assert result["original_total"] == 5
            assert result["new_total"] == 2
            assert result["cut_count"] == 3
            # 纯尾裁: 移除队尾 3 个, 头部(含已答与保底段)不动 — 不区分新旧题
            assert result["cut_kp_ids"] == [kps[2].id, kps[3].id, kps[4].id]
            await db.refresh(session)
            assert session.kp_queue == [str(kps[0].id), str(kps[1].id)]
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_reduce_requires_session_and_caps_cut():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_kps=3, daily_minutes=30)
        try:
            _pin()
            with pytest.raises(ValueError, match="没有进行中的会话"):
                await plan_service.reduce_daily_queue(db, plan.id, plan.user_id, reduce_by=3)
            session = await _mk_session(db, plan, [k.id for k in kps], current_index=1)
            await db.commit()
            result = await plan_service.reduce_daily_queue(db, plan.id, plan.user_id, reduce_by=99)
            await db.commit()
            assert result["cut_count"] == 2  # 上限 = 剩余未答数 len-current_index
            assert result["new_total"] == 1
            await db.refresh(session)
            assert session.kp_queue == [str(kps[0].id)]
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])
