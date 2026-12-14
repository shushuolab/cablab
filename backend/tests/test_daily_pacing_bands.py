"""daily pacing 分带调度 DB 级测试: rank_daily_candidates 八带细节 + _build_kp_queue 排布定量。

全部自播自清(共享库惯例), 直调服务函数, 不打 AI/API。
时钟统一钉在本地 12:00 (set_test_time) 消除"今日/昨日/24h 窗口"的时段抖动。
预算账本/冻结/EWMA 见 test_daily_pacing.py; 会话生命周期见 test_daily_pacing_session.py。
"""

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
from app.services import kp_scheduler
from app.services.kp_scheduler import KpCandidate
from app.services.plan_service import get_daily_queue
from app.services.session_service import _build_kp_queue, create_session
from sqlalchemy import delete, inspect, select, update

from tests.clock_fixture import set_test_time

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture(autouse=True)
async def _dispose_pool():
    yield
    await engine.dispose()


def _pin(hour: int = 12):
    """把测试时钟钉在今天本地 hour:00 — 今日/昨日/24h 窗口判定全部确定化。

    基准用真实时间而非 clock_now() — 后者在测试时钟已设置时返回模拟时间。
    """
    tz = ZoneInfo(get_settings().default_timezone)
    t = datetime.now(UTC).astimezone(tz).replace(hour=hour, minute=0, second=0, microsecond=0)
    set_test_time(t)
    return t


async def _alice(db) -> User:
    return (await db.execute(select(User).where(User.username == "alice"))).scalars().one()


async def _seed(db, *, n_kps: int, daily_minutes: int = 30, chapter_of=None, new_review_ratio=None):
    """播种 1 目标 + n 个 KP + 1 计划。chapter_of(i) 可指定各 KP 章号(默认全 0)。"""
    alice = await _alice(db)
    suffix = uuid4().hex[:6]
    outline = Outline(
        id=uuid4(),
        user_id=alice.id,
        domain=f"bands{suffix}",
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
            id=uuid4(),
            outline_id=outline.id,
            chapter_index=(chapter_of(i) if chapter_of else 0),
            title=f"KP{i}-{suffix}",
            description="d",
            order_index=i,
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
        new_review_ratio=new_review_ratio if new_review_ratio is not None else {"new": 0.6, "review": 0.4},
    )
    db.add(plan)
    await db.commit()
    return alice, outline, plan, kps


async def _wipe(outline_id: UUID):
    async with async_session_factory() as db:
        q_ids = select(Question.id).where(Question.outline_id == outline_id)
        sess_ids = select(Session.id).where(Session.plan_id.in_(select(Plan.id).where(Plan.outline_id == outline_id)))
        # plan_id=NULL 的会话按 outline 的 KP 反查 (清欠/expired 造数)
        kp_ids = select(KnowledgePoint.id).where(KnowledgePoint.outline_id == outline_id)
        extra_sess = select(Session.id).where(Session.current_question_id.in_(q_ids))
        await db.execute(delete(Response).where(Response.question_id.in_(q_ids)))
        await db.execute(delete(Response).where(Response.session_id.in_(sess_ids)))
        await db.execute(delete(Response).where(Response.session_id.in_(extra_sess)))
        await db.execute(
            update(Session)
            .where(Session.id.in_(sess_ids))
            .values(current_question_id=None, pre_generated_question_id=None)
        )
        await db.execute(delete(Session).where(Session.id.in_(sess_ids)))
        await db.execute(delete(Session).where(Session.id.in_(extra_sess)))
        await db.execute(delete(Question).where(Question.outline_id == outline_id))
        await db.execute(delete(ReviewSchedule).where(ReviewSchedule.outline_id == outline_id))
        await db.execute(delete(Plan).where(Plan.outline_id == outline_id))
        await db.execute(delete(KnowledgePoint).where(KnowledgePoint.id.in_(kp_ids)))
        await db.execute(delete(Outline).where(Outline.id == outline_id))
        await db.commit()


async def _seed_sched(db, outline, kp, user_id, *, next_review_at, last_counted_date=None, completed_count=0):
    db.add(
        ReviewSchedule(
            id=uuid4(),
            outline_id=outline.id,
            kp_id=kp.id,
            user_id=user_id,
            next_review_at=next_review_at,
            interval_days=1,
            completed_count=completed_count,
            last_counted_date=last_counted_date,
            status="pending",
        )
    )
    await db.commit()


async def _seed_answer(
    db,
    plan,
    kp,
    *,
    answered_at,
    correct=True,
    is_give_up=False,
    mastery=None,
    engagement=None,
    user_id=None,
):
    """播一条作答 (时刻显式给定, 配合钉死的测试时钟)。"""
    sess = Session(
        id=uuid4(),
        plan_id=plan.id if plan is not None else None,
        user_id=user_id if user_id is not None else plan.user_id,
        status="in_progress",
        type="normal",
        kp_queue=[str(kp.id)],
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
    verdict = "gave_up" if is_give_up else ("ai_correct" if correct else "ai_incorrect")
    score = mastery if mastery is not None else (None if is_give_up else (80.0 if correct else 30.0))
    db.add(
        Response(
            id=uuid4(),
            question_id=q.id,
            session_id=sess.id,
            user_answer="A",
            final_verdict=verdict,
            is_give_up=is_give_up,
            mastery_score=score,
            answered_at=answered_at,
            engagement_seconds=engagement,
        )
    )
    await db.commit()
    return sess


async def _seed_expired(db, plan, kp_ids_in_order, *, current_index=0):
    """手工造 expired 会话 — 生产代码没有写入方 (overdue 带的唯一触达途径)。"""
    sess = Session(
        id=uuid4(),
        plan_id=plan.id,
        user_id=plan.user_id,
        status="expired",
        type="normal",
        kp_queue=[str(k) for k in kp_ids_in_order],
        current_index=current_index,
    )
    db.add(sess)
    await db.commit()
    return sess


def _ids(candidates: list[KpCandidate]) -> list[UUID]:
    return [c.kp_id for c in candidates]


# ---------------------------------------------------------------------------
# rank_daily_candidates — 八个带的成员资格与带内排序
# ---------------------------------------------------------------------------


async def test_band_carry_order_and_invalid_skipped():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_kps=3)
        try:
            _pin()
            # kp3(=kps[2]) 同时有今日到点排期 — carry 优先认领, 不再落 due 带
            await _seed_sched(db, outline, kps[2], plan.user_id, next_review_at=clock_now())
            bands = await kp_scheduler.rank_daily_candidates(
                db,
                plan,
                carry_over_kps=[str(kps[2].id), str(kps[0].id), "not-a-uuid", str(uuid4())],
            )
            await db.commit()
            assert bands.carry == [kps[2].id, kps[0].id]  # 保调用方原序; 非法/未知 UUID 跳过
            assert kps[2].id not in _ids(bands.urgent)  # claimed 互斥: 不进 due
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_band_overdue_from_expired_session_queue_tail():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_kps=4)
        try:
            t = _pin()
            k1, k2, k3, _k4 = kps
            await _seed_expired(db, plan, [k1.id, k2.id, k3.id], current_index=1)
            # k3 今日已答对且强 (80≥70) → 债已还, 让位, 不落任何带
            await _seed_answer(db, plan, k3, answered_at=t - timedelta(hours=1), correct=True, mastery=80.0)
            bands = await kp_scheduler.rank_daily_candidates(db, plan)
            await db.commit()
            overdue = [c for c in bands.urgent if c.kind == "overdue"]
            assert _ids(overdue) == [k2.id]  # kp_queue[current_index:] 且今日已答跳过
            assert overdue[0].band == kp_scheduler.BAND_OVERDUE == 1000
            all_banded = set(bands.carry) | set(_ids(bands.urgent))
            for group in (bands.relearn, bands.new, bands.review, bands.filler):
                all_banded |= set(_ids(group))
            assert k3.id not in all_banded  # 答对且牢固 → 当日出局
            assert k1.id not in _ids(overdue)  # current_index 之前(已完成)不追债
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_band_giveup_desc_and_today_answered_skipped():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_kps=3)
        try:
            t = _pin()  # 本地 12:00; -20h/-22h 均落在昨日且入 24h 窗口
            k1, k2, k3 = kps
            await _seed_answer(db, plan, k1, answered_at=t - timedelta(hours=20), is_give_up=True)
            await _seed_answer(db, plan, k2, answered_at=t - timedelta(hours=22), is_give_up=True)
            await _seed_answer(db, plan, k3, answered_at=t - timedelta(hours=21), is_give_up=True)
            # k3 昨日放弃后今日已答对且强 → 不进 giveup 带, 也不进 relearn/filler
            await _seed_answer(db, plan, k3, answered_at=t - timedelta(hours=1), correct=True, mastery=80.0)
            bands = await kp_scheduler.rank_daily_candidates(db, plan)
            await db.commit()
            giveups = [c for c in bands.urgent if c.kind == "giveup"]
            assert _ids(giveups) == [k1.id, k2.id]  # 最近放弃在前 (20h 前 > 22h 前)
            assert giveups[0].band == kp_scheduler.BAND_GIVEUP == 900
            assert k3.id not in _ids(giveups)
            assert k3.id not in _ids(bands.relearn)
            assert k3.id not in _ids(bands.filler)
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_band_due_asc_by_next_review():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_kps=3)
        try:
            t = _pin()
            ka, kb, kc = kps
            # 乱序播种: 15:00 / 23:00 / 13:00 (均在今日日终前 → due 带)
            await _seed_sched(db, outline, ka, plan.user_id, next_review_at=t + timedelta(hours=3))
            await _seed_sched(db, outline, kb, plan.user_id, next_review_at=t + timedelta(hours=11))
            await _seed_sched(db, outline, kc, plan.user_id, next_review_at=t + timedelta(hours=1))
            bands = await kp_scheduler.rank_daily_candidates(db, plan)
            await db.commit()
            dues = [c for c in bands.urgent if c.kind == "due"]
            assert _ids(dues) == [kc.id, ka.id, kb.id]  # 按到点先后升序
            assert all(c.band == kp_scheduler.BAND_DUE == 800 for c in dues)
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_wrong_and_giveup_answers_are_not_requeued():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_kps=3)
        try:
            t = _pin()
            ka, kb, kc = kps
            await _seed_answer(db, plan, ka, answered_at=t - timedelta(hours=2), correct=False, mastery=30.0)
            await _seed_answer(db, plan, kb, answered_at=t - timedelta(hours=2), is_give_up=True)  # min_score None→0
            await _seed_answer(db, plan, kc, answered_at=t - timedelta(hours=2), correct=False, mastery=50.0)
            bands = await kp_scheduler.rank_daily_candidates(db, plan)
            await db.commit()
            assert bands.relearn == []
            queue, _ = await _build_kp_queue(db, plan)
            assert queue == []
            assert await kp_scheduler.remaining_today(db, plan) > 0
            await db.execute(update(Session).where(Session.plan_id == plan.id).values(status="completed"))
            await db.commit()
            # 做完实际题量后, 首页预览为空且不能再创建追加会话。
            preview = await get_daily_queue(db, plan.id, plan.user_id)
            assert preview["total"] == 0
            with pytest.raises(ValueError, match="今日学习目标已完成"):
                await create_session(db, plan.user_id, plan.id)
            # 跨日后可以正常复习这些知识点。
            set_test_time(t + timedelta(days=1))
            tomorrow_queue, _ = await _build_kp_queue(db, plan)
            assert set(tomorrow_queue) == {str(kp.id) for kp in kps}
            await db.commit()
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_band_new_chapter_then_order():
    async with async_session_factory() as db:
        # KP 播种顺序 order_index=0..5, 章号打乱 1,0,1,0,0,1 → new 带按 (chapter, order)
        _alice, outline, plan, kps = await _seed(db, n_kps=6, chapter_of=lambda i: (i + 1) % 2)
        try:
            _pin()
            bands = await kp_scheduler.rank_daily_candidates(db, plan)
            await db.commit()
            expected = sorted(kps, key=lambda k: (k.chapter_index, k.order_index))
            assert _ids(bands.new) == [k.id for k in expected]
            assert all(c.band == kp_scheduler.BAND_NEW == 300 for c in bands.new)
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_band_review_nearest_first():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_kps=4)
        try:
            t = _pin()
            ka, kb, kc, kd = kps
            await _seed_sched(db, outline, ka, plan.user_id, next_review_at=t + timedelta(days=3))
            await _seed_sched(db, outline, kb, plan.user_id, next_review_at=t + timedelta(days=1, hours=1))
            await _seed_sched(db, outline, kc, plan.user_id, next_review_at=t + timedelta(days=2))
            # kd 今日已答对且强, 即使排期在未来也不进 review 带 (今日已被服务过)
            await _seed_sched(db, outline, kd, plan.user_id, next_review_at=t + timedelta(days=5))
            await _seed_answer(db, plan, kd, answered_at=t - timedelta(hours=1), correct=True, mastery=80.0)
            bands = await kp_scheduler.rank_daily_candidates(db, plan)
            await db.commit()
            assert _ids(bands.review) == [kb.id, kc.id, ka.id]  # 到点近的在前
            assert kd.id not in _ids(bands.review)
            assert all(c.band == kp_scheduler.BAND_REVIEW == 200 for c in bands.review)
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_correct_answers_are_not_repeated_to_fill_budget():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_kps=3)
        try:
            t = _pin()
            ka, kb, kc = kps
            await _seed_answer(db, plan, ka, answered_at=t - timedelta(hours=1), correct=True, mastery=69.0)
            await _seed_answer(db, plan, kb, answered_at=t - timedelta(hours=1), correct=True, mastery=50.0)
            await _seed_answer(db, plan, kc, answered_at=t - timedelta(hours=1), correct=True, mastery=80.0)
            bands = await kp_scheduler.rank_daily_candidates(db, plan)
            await db.commit()
            # strength<70 才补位, 最弱在前; 69 是边界内, 80 当日出局
            assert bands.filler == []
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_every_kp_exactly_one_band():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_kps=8)
        try:
            t = _pin()
            k_carry, k_over, k_give, k_due, k_re, k_new, k_rev, k_fill = kps
            await _seed_expired(db, plan, [k_over.id], current_index=0)
            await _seed_answer(db, plan, k_give, answered_at=t - timedelta(hours=20), is_give_up=True)
            await _seed_sched(db, outline, k_due, plan.user_id, next_review_at=t + timedelta(hours=1))
            await _seed_answer(db, plan, k_re, answered_at=t - timedelta(hours=2), correct=False, mastery=30.0)
            await _seed_sched(db, outline, k_rev, plan.user_id, next_review_at=t + timedelta(days=2))
            await _seed_answer(db, plan, k_fill, answered_at=t - timedelta(hours=1), correct=True, mastery=50.0)
            bands = await kp_scheduler.rank_daily_candidates(db, plan, carry_over_kps=[str(k_carry.id)])
            await db.commit()

            grouped = {
                "carry": list(bands.carry),
                "overdue": _ids([c for c in bands.urgent if c.kind == "overdue"]),
                "giveup": _ids([c for c in bands.urgent if c.kind == "giveup"]),
                "due": _ids([c for c in bands.urgent if c.kind == "due"]),
                "relearn": _ids(bands.relearn),
                "new": _ids(bands.new),
                "review": _ids(bands.review),
                "filler": _ids(bands.filler),
            }
            expected = {
                "carry": [k_carry.id],
                "overdue": [k_over.id],
                "giveup": [k_give.id],
                "due": [k_due.id],
                "relearn": [],
                "new": [k_new.id],
                "review": [k_rev.id],
                "filler": [],
            }
            assert grouped == expected
            flat = [kid for ids in grouped.values() for kid in ids]
            assert len(flat) == len(set(flat)) == 6  # 每 KP 恰落一带, 两两不相交
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_today_answered_excluded_from_guaranteed_new_review():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_kps=1)
        try:
            t = _pin()
            kp = kps[0]
            # 今日到点的排期 + 今日已答对且强 → 保底/new/review 全部不收, filler 也不收
            await _seed_sched(db, outline, kp, plan.user_id, next_review_at=t + timedelta(hours=1))
            await _seed_answer(db, plan, kp, answered_at=t - timedelta(minutes=30), correct=True, mastery=80.0)
            bands = await kp_scheduler.rank_daily_candidates(db, plan)
            await db.commit()
            assert bands.carry == []
            assert bands.urgent == []  # due 债已还
            assert bands.new == []
            assert bands.review == []
            assert bands.filler == []
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


# ---------------------------------------------------------------------------
# _build_kp_queue — 保底段 + 柔性段排布定量
# ---------------------------------------------------------------------------


async def test_queue_guaranteed_full_then_flex_slots():
    async with async_session_factory() as db:
        # daily_minutes=9 → N=round(540/105)=5; 2 个 due 保底 + 5 个 new
        _alice, outline, plan, kps = await _seed(db, n_kps=7, daily_minutes=9)
        try:
            t = _pin()
            due_a, due_b = kps[0], kps[1]
            await _seed_sched(db, outline, due_a, plan.user_id, next_review_at=t + timedelta(hours=2))
            await _seed_sched(db, outline, due_b, plan.user_id, next_review_at=t + timedelta(hours=1))
            queue, flexible_from = await _build_kp_queue(db, plan)
            await db.commit()  # 释放 plan 行锁, 防 teardown 死锁
            assert queue[:2] == [str(due_b.id), str(due_a.id)]  # 保底段全量, due 到点升序
            assert flexible_from == 2
            assert len(queue) == 5  # flex_slots = N(5) - 保底(2) = 3, 全用 new 补
            assert queue[2:] == [str(k.id) for k in kps[2:5]]  # new 按大纲序
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_queue_flex_slots_floor_zero_debt_overflow():
    async with async_session_factory() as db:
        # daily_minutes=3 → N=2, 但保底债 4 条 → 债全量入队不截断, 柔性段为 0
        _alice, outline, plan, kps = await _seed(db, n_kps=6, daily_minutes=3)
        try:
            t = _pin()
            dues = kps[:4]
            for i, kp in enumerate(dues):
                await _seed_sched(db, outline, kp, plan.user_id, next_review_at=t + timedelta(minutes=30 * i))
            queue, flexible_from = await _build_kp_queue(db, plan)
            await db.commit()
            assert flexible_from == 2
            assert len(queue) == 2  # flex_slots = max(0, 2-4) = 0
            assert queue == [str(kp.id) for kp in dues[:2]]
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_queue_interleave_honors_new_review_ratio():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_kps=15, daily_minutes=18)
        try:
            t = _pin()
            reviews = kps[:7]
            for i, kp in enumerate(reviews):
                await _seed_sched(db, outline, kp, plan.user_id, next_review_at=t + timedelta(days=1, hours=i))
            news = kps[7:]
            queue, flexible_from = await _build_kp_queue(db, plan)
            await db.commit()
            assert flexible_from == 0
            assert len(queue) == 10
            new_keys = {str(k.id) for k in news}
            assert sum(kid in new_keys for kid in queue) == 6
            assert [kid for kid in queue if kid not in new_keys] == [str(k.id) for k in reviews[:4]]
            assert [kid for kid in queue if kid in new_keys] == [str(k.id) for k in news[:6]]
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_queue_backfill_remaining_new_then_filler():
    async with async_session_factory() as db:
        # daily_minutes=18 → N=10; 今日已答 1 条(filler 来源) → remaining=9
        # 1 review + 7 new + 1 filler; ratio=None → 默认 {0.6,0.4} → new_count=int(9*0.6)=5
        _alice, outline, plan, kps = await _seed(db, n_kps=9, daily_minutes=18, new_review_ratio=None)
        try:
            t = _pin()
            rv = kps[0]
            news = kps[1:8]
            fill = kps[8]
            await _seed_sched(db, outline, rv, plan.user_id, next_review_at=t + timedelta(days=1))
            await _seed_answer(db, plan, fill, answered_at=t - timedelta(hours=1), correct=True, mastery=50.0)
            queue, flexible_from = await _build_kp_queue(db, plan)
            await db.commit()
            assert flexible_from == 0
            # 交错段: rv 后 new_list(n0..n4) 逐个补; 候选耗尽后先补剩余 new(n5,n6) 再 filler
            assert len(queue) == 9
            assert queue.count(str(rv.id)) == 1
            assert str(fill.id) not in queue
            assert {str(k.id) for k in news}.issubset(set(queue))
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])
