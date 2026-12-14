"""每周自动调整 new_review_ratio (auto_adjust_ratio + main._weekly_auto_adjust) DB 级测试。

覆盖: 调整规则 (高/低/中掌握度、0.9 封顶、开关) + 后台循环 wiring (周一门禁) +
同日重复触发时只调整一次。

每个测试创建并清理自己的数据，验证调度时用记录桩，避免调整其他计划。
"""

from datetime import datetime, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from app.core.clock import now as clock_now
from app.core.clock import today as clock_today
from app.core.config import get_settings
from app.core.database import async_session_factory, engine
from app.main import _weekly_auto_adjust
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.question import Question
from app.models.response import Response
from app.models.review_schedule import ReviewSchedule
from app.models.session import Session
from app.models.user import User
from app.services import plan_service
from sqlalchemy import delete, select, update

from tests.clock_fixture import set_test_time

pytestmark = pytest.mark.asyncio

_TZ = ZoneInfo(get_settings().default_timezone)
_MONDAY = datetime(2026, 10, 26, 10, 0, tzinfo=_TZ)  # 本地周一上午
_TUESDAY = datetime(2026, 10, 27, 10, 0, tzinfo=_TZ)


@pytest_asyncio.fixture(autouse=True)
async def _dispose_pool():
    yield
    await engine.dispose()


async def _alice(db) -> User:
    return (await db.execute(select(User).where(User.username == "alice"))).scalars().one()


async def _seed_plan(db, *, mastery_tags: list[str], ratio=None, auto_adjust_enabled=True):
    """播种 1 目标 + 按 mastery_tags 打标签的 KP + 1 计划。"""
    alice = await _alice(db)
    suffix = uuid4().hex[:6]
    outline = Outline(
        id=uuid4(),
        user_id=alice.id,
        domain=f"adj{suffix}",
        depth_type="basic",
        chapters_json=[],
        status="active",
        is_locked=True,
    )
    db.add(outline)
    await db.flush()
    kps = []
    for i, tag in enumerate(mastery_tags):
        kp = KnowledgePoint(
            id=uuid4(),
            outline_id=outline.id,
            chapter_index=0,
            title=f"KP{i}-{suffix}",
            description="d",
            order_index=i,
            mastery_tag=tag,
        )
        db.add(kp)
        await db.flush()
        kps.append(kp)
    plan = Plan(
        id=uuid4(),
        outline_id=outline.id,
        user_id=alice.id,
        daily_minutes=30,
        total_questions=10,
        question_strategy={},
        status="active",
        new_review_ratio=ratio if ratio is not None else {"new": 0.6, "review": 0.4},
        auto_adjust_enabled=auto_adjust_enabled,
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


async def _adjust(db, plan) -> Plan:
    p = await plan_service.auto_adjust_ratio(db, plan.id, plan.user_id)
    await db.commit()  # 释放 auto_adjust 经 flush 持有的 plan 行锁, 防 teardown 死锁
    return p


# ---------------------------------------------------------------------------
# 调整规则: >=0.75 升新题 / <0.60 升复习 / 其间不动 / 封顶 0.9 / 开关
# ---------------------------------------------------------------------------


async def test_high_mastery_raises_new_ratio():
    async with async_session_factory() as db:
        _alice, outline, plan, _kps = await _seed_plan(db, mastery_tags=["mastered"] * 3 + ["unknown"])
        try:
            p = await _adjust(db, plan)  # 3/4 = 0.75 ≥ 0.75
            assert p.new_review_ratio == {"new": 0.7, "review": 0.3}
        finally:
            await _wipe(outline.id)


async def test_low_mastery_raises_review_ratio():
    async with async_session_factory() as db:
        _alice, outline, plan, _kps = await _seed_plan(db, mastery_tags=["unknown"] * 4)
        try:
            p = await _adjust(db, plan)  # 0/4 < 0.60
            assert p.new_review_ratio == {"new": 0.5, "review": 0.5}
        finally:
            await _wipe(outline.id)


async def test_mid_mastery_no_shift():
    async with async_session_factory() as db:
        _alice, outline, plan, _kps = await _seed_plan(db, mastery_tags=["mastered"] * 3 + ["unknown"] * 2)
        try:
            p = await _adjust(db, plan)  # 3/5 = 0.60 ∈ [0.60, 0.75) → 不动
            assert p.new_review_ratio == {"new": 0.6, "review": 0.4}
        finally:
            await _wipe(outline.id)


async def test_ratio_caps_at_0_9():
    async with async_session_factory() as db:
        # 高掌握: new 0.85 + 0.1 → 封顶 0.9 (不越 0.95)
        _a1, outline_hi, plan_hi, _k1 = await _seed_plan(
            db, mastery_tags=["mastered"] * 3 + ["unknown"], ratio={"new": 0.85, "review": 0.15}
        )
        # 低掌握: review 0.85 + 0.1 → 封顶 0.9
        _a2, outline_lo, plan_lo, _k2 = await _seed_plan(
            db, mastery_tags=["unknown"] * 4, ratio={"new": 0.15, "review": 0.85}
        )
        try:
            p_hi = await _adjust(db, plan_hi)
            assert p_hi.new_review_ratio == {"new": 0.9, "review": 0.1}
            p_lo = await _adjust(db, plan_lo)
            assert p_lo.new_review_ratio == {"new": 0.1, "review": 0.9}
        finally:
            await _wipe(outline_hi.id)
            await _wipe(outline_lo.id)


async def test_disabled_returns_untouched():
    async with async_session_factory() as db:
        _alice, outline, plan, _kps = await _seed_plan(db, mastery_tags=["mastered"] * 4, auto_adjust_enabled=False)
        try:
            p = await _adjust(db, plan)  # 全 mastered 但开关关闭 → 原样
            assert p.new_review_ratio == {"new": 0.6, "review": 0.4}
        finally:
            await _wipe(outline.id)


# ---------------------------------------------------------------------------
# 后台循环 wiring: 周一门禁 (记录桩替换 auto_adjust_ratio, 防污染全库计划)
# ---------------------------------------------------------------------------


async def test_weekly_loop_skips_non_monday(monkeypatch):
    _alice_row = None
    calls: list[UUID] = []

    async def _rec(db, plan_id, user_id):
        calls.append(plan_id)

    async with async_session_factory() as db:
        _alice_row, outline, _plan, _kps = await _seed_plan(db, mastery_tags=["mastered"] * 4)
    try:
        monkeypatch.setattr(plan_service, "auto_adjust_ratio", _rec)
        set_test_time(_TUESDAY)
        await _weekly_auto_adjust()
        assert calls == []  # 非周一直接早退, 一个计划都不碰
    finally:
        await _wipe(outline.id)


async def test_weekly_loop_monday_invokes_per_enabled_plan(monkeypatch):
    calls: list[UUID] = []

    async def _rec(db, plan_id, user_id):
        calls.append(plan_id)

    async with async_session_factory() as db:
        _alice, outline, plan, _kps = await _seed_plan(db, mastery_tags=["mastered"] * 4)
        plan_id = plan.id
    try:
        monkeypatch.setattr(plan_service, "auto_adjust_ratio", _rec)
        set_test_time(_MONDAY)
        await _weekly_auto_adjust()
        assert plan_id in calls  # 本测试计划在周一被逐个调整 (记录桩不写库)
    finally:
        await _wipe(outline.id)


# ---------------------------------------------------------------------------
# 周一后台循环重复触发时，同日只调整一次。
# ---------------------------------------------------------------------------


async def test_same_day_second_call_noop():
    async with async_session_factory() as db:
        _alice, outline, plan, _kps = await _seed_plan(db, mastery_tags=["mastered"] * 3 + ["unknown"])
        try:
            p = await _adjust(db, plan)
            assert p.new_review_ratio == {"new": 0.7, "review": 0.3}  # 第一次正常调整
            assert p.last_auto_adjust_date == clock_today()  # 守卫状态落库
            p = await _adjust(db, plan)
            # 同日第二次 (模拟周一 hourly loop 的下一跳) → 不再调整
            assert p.new_review_ratio == {"new": 0.7, "review": 0.3}
            assert p.last_auto_adjust_date == clock_today()
        finally:
            await _wipe(outline.id)


async def test_adjusts_again_next_week():
    async with async_session_factory() as db:
        _alice, outline, plan, _kps = await _seed_plan(db, mastery_tags=["mastered"] * 3 + ["unknown"])
        try:
            p = await _adjust(db, plan)
            assert p.new_review_ratio == {"new": 0.7, "review": 0.3}
            # 下周再调 → 守卫按"本地日"而非永久锁, 应恢复调整
            set_test_time(clock_now() + timedelta(days=7))
            p = await _adjust(db, plan)
            assert p.new_review_ratio == {"new": 0.8, "review": 0.2}
            assert p.last_auto_adjust_date == clock_today()  # 记录当天的调整日期
        finally:
            await _wipe(outline.id)
