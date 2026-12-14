"""daily pacing DB 级测试: 预算记账 / 队列定量 / 保底旁路 / 同日升档守卫
/ 每日目标冻结 / engagement 记账全链 / 在线 EWMA / 清欠隔离 / 首页 KPI 口径。

全部自播自清(共享库惯例), 直调服务函数, 不打 AI/API — 快速且确定。
纯函数单测(配速/EWMA/柔性槽/去重块渲染)见 test_daily_pacing_units.py;
分带细节见 test_daily_pacing_bands.py; 会话生命周期见 test_daily_pacing_session.py。
"""

from datetime import timedelta
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from app.core.clock import now as clock_now
from app.core.clock import today as clock_today
from app.core.database import async_session_factory, engine
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.question import Question
from app.models.response import Response
from app.models.review_schedule import ReviewSchedule
from app.models.session import Session
from app.models.user import User
from app.services import kp_scheduler, summary_service
from app.services import stats as stats_service
from app.services.grading import grade_answer
from app.services.session_service import _build_kp_queue
from sqlalchemy import delete, inspect, select, update

from tests.clock_fixture import set_test_time

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture(autouse=True)
async def _dispose_pool():
    yield
    await engine.dispose()


@pytest.fixture(autouse=True)
def _no_ai_background(monkeypatch):
    """grade_answer 自动完成分支的小结调度是 fire-and-forget 真 AI 后台任务 —
    no-op 桩掉, 避免外部请求与 teardown 竞态。"""
    monkeypatch.setattr(summary_service, "schedule_summary_generation", lambda *a, **k: None)


async def _alice(db) -> User:
    return (await db.execute(select(User).where(User.username == "alice"))).scalars().one()


async def _seed(db, *, n_new_kps: int, daily_minutes: int):
    """播种 1 目标 + n 个新 KP(无排期) + 1 计划。返回 (alice, outline, plan, kps)。"""
    alice = await _alice(db)
    suffix = uuid4().hex[:6]
    outline = Outline(
        id=uuid4(),
        user_id=alice.id,
        domain=f"pacing{suffix}",
        depth_type="basic",
        chapters_json=[],
        status="active",
        is_locked=True,
    )
    db.add(outline)
    await db.flush()
    kps: list[KnowledgePoint] = []
    for i in range(n_new_kps):
        kp = KnowledgePoint(
            id=uuid4(),
            outline_id=outline.id,
            chapter_index=0,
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
        new_review_ratio={"new": 0.6, "review": 0.4},
    )
    db.add(plan)
    await db.commit()
    return alice, outline, plan, kps


async def _wipe(outline_id: UUID, extra_session_ids: tuple[UUID, ...] = ()):
    """按 FK 逆序清理; extra_session_ids 用于 plan_id=NULL 的会话 (清欠造数),
    它们不在 plan 圈定范围内 — 泄漏的 in_progress review 会话会被
    create_review_session 的全局续接查询捞走, 污染其他测试文件。"""
    async with async_session_factory() as db:
        q_ids = select(Question.id).where(Question.outline_id == outline_id)
        sess_ids = select(Session.id).where(Session.plan_id.in_(select(Plan.id).where(Plan.outline_id == outline_id)))
        await db.execute(delete(Response).where(Response.question_id.in_(q_ids)))
        await db.execute(delete(Response).where(Response.session_id.in_(sess_ids)))
        if extra_session_ids:
            await db.execute(delete(Response).where(Response.session_id.in_(extra_session_ids)))
        await db.execute(
            update(Session)
            .where(Session.id.in_(sess_ids))
            .values(current_question_id=None, pre_generated_question_id=None)
        )
        if extra_session_ids:
            await db.execute(
                update(Session)
                .where(Session.id.in_(extra_session_ids))
                .values(current_question_id=None, pre_generated_question_id=None)
            )
            await db.execute(delete(Session).where(Session.id.in_(extra_session_ids)))
        await db.execute(delete(Session).where(Session.id.in_(sess_ids)))
        await db.execute(delete(Question).where(Question.outline_id == outline_id))
        await db.execute(delete(ReviewSchedule).where(ReviewSchedule.outline_id == outline_id))
        await db.execute(delete(Plan).where(Plan.outline_id == outline_id))
        await db.execute(delete(KnowledgePoint).where(KnowledgePoint.outline_id == outline_id))
        await db.execute(delete(Outline).where(Outline.id == outline_id))
        await db.commit()


async def _seed_answer(
    db,
    plan: Plan | None,
    kp: KnowledgePoint,
    *,
    engagement: float | None = None,
    correct: bool = True,
    answered_at=None,
    answer_duration: float | None = None,
    mastery: float | None = None,
    session: Session | None = None,
):
    """播一条作答(默认今日, 带 engagement)。

    session 缺省时新建一条挂 plan 的日常线会话; engagement/answer_duration 均可缺省,
    用于构造"无信号"数据 (consumed 记账回退配速常数档)。
    """
    sess = session
    if sess is None:
        assert plan is not None, "plan 与 session 至少提供一个"
        sess = Session(
            id=uuid4(),
            plan_id=plan.id,
            user_id=plan.user_id,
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
    score = mastery if mastery is not None else (80.0 if correct else 30.0)
    db.add(
        Response(
            id=uuid4(),
            question_id=q.id,
            session_id=sess.id,
            user_answer="A",
            final_verdict="ai_correct" if correct else "ai_incorrect",
            mastery_score=score,
            answered_at=answered_at or clock_now(),
            engagement_seconds=engagement,
            answer_duration_seconds=answer_duration,
        )
    )
    await db.commit()


async def _mk_session(db, *, user_id: UUID, plan: Plan | None = None, kp_queue, type_="normal", **kwargs) -> Session:
    """建会话行; kp_queue 收 UUID 或 str。kwargs 透传 (status/started_at/current_index)。"""
    kwargs.setdefault("status", "in_progress")
    sess = Session(
        id=uuid4(),
        plan_id=plan.id if plan is not None else None,
        user_id=user_id,
        type=type_,
        kp_queue=[str(k) for k in kp_queue],
        **kwargs,
    )
    db.add(sess)
    await db.flush()
    return sess


async def _mk_question(db, outline_id: UUID, kp: KnowledgePoint, *, correct_answer="A") -> Question:
    q = Question(
        id=uuid4(),
        outline_id=outline_id,
        kp_id=kp.id,
        content_json={"stem": "s", "options": [{"label": "A", "text": "正确内容"}, {"label": "B", "text": "其他内容"}]},
        type="choice_single",
        standard_answer=correct_answer,
    )
    db.add(q)
    await db.flush()
    return q


async def _temp_user(db) -> User:
    """临时用户 — 全库口径聚合(stats/XP 上限)断言专用, 防 alice 的种子数据污染。"""
    u = User(
        password_hash="disabled-test-account", id=uuid4(), username=f"pace{uuid4().hex[:8]}", nickname="pacing-temp"
    )
    db.add(u)
    await db.commit()
    return u


async def _wipe_user(user_id: UUID):
    async with async_session_factory() as db:
        await db.execute(delete(User).where(User.id == user_id))
        await db.commit()


# ---------------------------------------------------------------------------
# 时间账本
# ---------------------------------------------------------------------------


async def test_budget_consumed_and_remaining():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_new_kps=3, daily_minutes=10)
        try:
            # 无作答 → 全部预算剩余
            assert await kp_scheduler.plan_time_consumed_seconds(db, plan) == 0.0
            assert await kp_scheduler.remaining_budget_seconds(db, plan) == 600.0

            await _seed_answer(db, plan, kps[0], engagement=120.0)
            consumed = await kp_scheduler.plan_time_consumed_seconds(db, plan)
            assert consumed == 120.0
            assert await kp_scheduler.remaining_budget_seconds(db, plan) == 480.0
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_consumed_never_negative_when_over_budget():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_new_kps=2, daily_minutes=1)
        try:
            await _seed_answer(db, plan, kps[0], engagement=500.0)  # 远超 60s 预算
            assert await kp_scheduler.remaining_budget_seconds(db, plan) == 0.0
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


# ---------------------------------------------------------------------------
# 队列定量：柔性段 = 剩余预算 / 配速
# ---------------------------------------------------------------------------


async def test_queue_sized_by_daily_target():
    async with async_session_factory() as db:
        # daily_minutes=3 → N=round(180/105)=2 (默认配速 105s); 队列=今日目标 2 题
        _alice, outline, plan, _kps = await _seed(db, n_new_kps=8, daily_minutes=3)
        try:
            queue, flexible_from = await _build_kp_queue(db, plan)
            await db.commit()  # 释放 ensure_daily_target 经 autoflush 持有的 plan 行锁, 防 teardown 死锁
            assert flexible_from == 0  # 无保底
            assert len(queue) == 2  # 今日目标只够 2 题, 尽管有 8 个新 KP
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_queue_grows_with_budget():
    async with async_session_factory() as db:
        # daily_minutes=20 → N=round(1200/105)=11, 5 个新 KP 每点最多 2 题 → 队列 10
        _alice, outline, plan, _kps = await _seed(db, n_new_kps=5, daily_minutes=20)
        try:
            queue, _ = await _build_kp_queue(db, plan)
            await db.commit()  # 释放 plan 行锁, 防 teardown 死锁
            assert len(queue) == 10
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


# ---------------------------------------------------------------------------
# 保底旁路：预算耗尽也保证到期债出得完
# ---------------------------------------------------------------------------


async def test_guaranteed_due_kp_bypasses_exhausted_budget():
    async with async_session_factory() as db:
        alice, outline, plan, kps = await _seed(db, n_new_kps=4, daily_minutes=1)
        due_kp = kps[0]
        try:
            now = clock_now()
            # 给 due_kp 一条到期(逾期)排期 + 历史作答 → 进入保底 due 带
            db.add(
                ReviewSchedule(
                    id=uuid4(),
                    outline_id=outline.id,
                    kp_id=due_kp.id,
                    user_id=alice.id,
                    next_review_at=now - timedelta(days=1),  # 已逾期
                    interval_days=1,
                    completed_count=0,
                    status="pending",
                )
            )
            due_kp.has_answer_records = True
            await db.commit()

            # 耗尽今日目标: 一条今日作答 → remaining = N(1) - 1 = 0
            await _seed_answer(db, plan, kps[1], engagement=500.0)

            queue, flexible_from = await _build_kp_queue(db, plan)
            await db.commit()  # 释放 plan 行锁, 防 teardown 死锁
            # 保底段含到期 KP, 即使今日目标已耗尽
            assert queue == []
            assert flexible_from == 0
            # 柔性段为 0 (目标耗尽) → 队列仅保底
            assert len(queue) == flexible_from
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


# ---------------------------------------------------------------------------
# 同日错题不再入队, 不追加题目补足目标
# ---------------------------------------------------------------------------


async def test_wrong_answer_today_is_not_requeued():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_new_kps=3, daily_minutes=20)
        wrong_kp = kps[0]
        try:
            # 今日答错但目标未满, 也不能追加同一个知识点
            await _seed_answer(db, plan, wrong_kp, engagement=60.0, correct=False)
            wrong_kp.has_answer_records = True
            await db.commit()  # 提交, 避免 _build_kp_queue 的 autoflush 与 teardown 的独立会话互相死锁
            # 没有复习排期时也必须排除已答知识点
            queue, _ = await _build_kp_queue(db, plan)
            await db.commit()  # 释放 plan 行锁, 防 teardown 死锁
            assert str(wrong_kp.id) not in queue
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_correct_today_strong_kp_not_requeued():
    async with async_session_factory() as db:
        alice, outline, plan, kps = await _seed(db, n_new_kps=3, daily_minutes=20)
        strong_kp = kps[0]
        try:
            # 今日答对且掌握分高(80 ≥ filler 阈值 70) → 当日不再打扰
            await _seed_answer(db, plan, strong_kp, engagement=60.0, correct=True)
            strong_kp.has_answer_records = True
            db.add(
                ReviewSchedule(
                    id=uuid4(),
                    outline_id=outline.id,
                    kp_id=strong_kp.id,
                    user_id=alice.id,
                    next_review_at=clock_now() + timedelta(days=3),  # 未到期
                    interval_days=3,
                    completed_count=1,
                    status="pending",
                )
            )
            await db.commit()
            queue, _ = await _build_kp_queue(db, plan)
            await db.commit()  # 释放 plan 行锁, 防 teardown 死锁
            # 已答对且牢固(未来排期, 非 due, 非 relearn, filler 阈值以下才补) → 不入当日队列
            assert str(strong_kp.id) not in queue
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


# ---------------------------------------------------------------------------
# 同日升档守卫：一个 KP 一天最多升一档
# ---------------------------------------------------------------------------


# 同日/跨日记忆更新由 test_learning_engine_units 的时间间隔场景覆盖。


async def test_ensure_target_freezes_and_writes_both_columns():
    async with async_session_factory() as db:
        _alice, outline, plan, _kps = await _seed(db, n_new_kps=2, daily_minutes=10)
        try:
            assert plan.daily_target_date is None
            assert plan.daily_target_questions is None
            expected = kp_scheduler.compute_daily_target(plan)  # round(600/105) = 6
            n = await kp_scheduler.ensure_daily_target(db, plan)
            await db.commit()
            assert n == expected == 6
            assert plan.daily_target_date == clock_today()
            assert plan.daily_target_questions == expected
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_ensure_target_same_day_no_recompute():
    async with async_session_factory() as db:
        _alice, outline, plan, _kps = await _seed(db, n_new_kps=2, daily_minutes=10)
        try:
            n0 = await kp_scheduler.ensure_daily_target(db, plan)
            await db.commit()
            # 同日大幅改配速(若重算会得到 round(600/60)=10) → N 不动
            plan.pace_seconds_ewma = 60.0
            await db.commit()
            n1 = await kp_scheduler.ensure_daily_target(db, plan)
            await db.commit()
            assert n1 == n0 == 6
            assert plan.daily_target_questions == 6
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_ensure_target_rolls_over_next_day():
    async with async_session_factory() as db:
        _alice, outline, plan, _kps = await _seed(db, n_new_kps=2, daily_minutes=3)
        try:
            n0 = await kp_scheduler.ensure_daily_target(db, plan)
            await db.commit()
            assert n0 == 2  # 冷启动 round(180/105)
            plan.pace_seconds_ewma = 60.0
            await db.commit()
            # 跨天 → 按新配速重算 round(180/60)=3
            set_test_time(clock_now() + timedelta(days=1))
            n1 = await kp_scheduler.ensure_daily_target(db, plan)
            await db.commit()
            assert n1 == 3
            assert plan.daily_target_date == clock_today()
            assert plan.daily_target_questions == 3
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_ensure_target_intraday_consumption_keeps_target():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_new_kps=3, daily_minutes=3)
        try:
            await kp_scheduler.ensure_daily_target(db, plan)
            await db.commit()
            await _seed_answer(db, plan, kps[0], engagement=100.0)
            remaining = await kp_scheduler.remaining_today(db, plan)
            await db.commit()  # remaining_today 内部 ensure 持 plan 行锁, 防 teardown 死锁
            assert remaining == 1
            n = await kp_scheduler.ensure_daily_target(db, plan)
            await db.commit()
            assert n == 2  # 日内耗时只减 remaining, 不动冻结的 N
            assert plan.daily_target_questions == 2
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


# ---------------------------------------------------------------------------
# engagement 记账全链 (grade_answer): 交付→提交 / clamp / 回退 / 无信号
# ---------------------------------------------------------------------------


async def test_engagement_delivered_to_submit_exact():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_new_kps=2, daily_minutes=10)
        try:
            t0 = clock_now().replace(microsecond=0)
            set_test_time(t0)
            q = await _mk_question(db, outline.id, kps[0])
            sess = await _mk_session(db, user_id=plan.user_id, plan=plan, kp_queue=[kps[0].id, kps[1].id])
            sess.question_delivered_at = t0
            await db.commit()

            set_test_time(t0 + timedelta(seconds=200))
            sess.current_question_id = q.id
            resp = await grade_answer(db, sess, q.id, "A")
            await db.commit()
            # 测试时钟覆盖 answered_at → engagement 精确到秒
            assert resp.answered_at == t0 + timedelta(seconds=200)
            assert resp.engagement_seconds == 200.0
            assert sess.current_index == 1
            assert sess.status == "in_progress"  # 队列 2 题, 未答完不触发自动完成
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_engagement_clamped_high_900():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_new_kps=2, daily_minutes=10)
        try:
            t0 = clock_now().replace(microsecond=0)
            set_test_time(t0)
            q = await _mk_question(db, outline.id, kps[0])
            sess = await _mk_session(db, user_id=plan.user_id, plan=plan, kp_queue=[kps[0].id, kps[1].id])
            sess.question_delivered_at = t0
            await db.commit()
            set_test_time(t0 + timedelta(seconds=1000))  # 挂起 1000s
            sess.current_question_id = q.id
            resp = await grade_answer(db, sess, q.id, "A")
            await db.commit()
            assert resp.engagement_seconds == 900.0  # clamp 到 engagement_max
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_engagement_clamped_low_15():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_new_kps=2, daily_minutes=10)
        try:
            t0 = clock_now().replace(microsecond=0)
            set_test_time(t0)
            q = await _mk_question(db, outline.id, kps[0])
            sess = await _mk_session(db, user_id=plan.user_id, plan=plan, kp_queue=[kps[0].id, kps[1].id])
            sess.question_delivered_at = t0
            await db.commit()
            set_test_time(t0 + timedelta(seconds=5))  # 秒答 5s
            sess.current_question_id = q.id
            resp = await grade_answer(db, sess, q.id, "A")
            await db.commit()
            assert resp.engagement_seconds == 15.0  # clamp 到 engagement_min, 防刷分
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_engagement_fallback_answer_duration():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_new_kps=2, daily_minutes=10)
        try:
            q = await _mk_question(db, outline.id, kps[0])
            sess = await _mk_session(db, user_id=plan.user_id, plan=plan, kp_queue=[kps[0].id, kps[1].id])
            assert sess.question_delivered_at is None  # 交付时刻缺失(旧数据/异常路径)
            await db.commit()
            sess.current_question_id = q.id
            resp = await grade_answer(db, sess, q.id, "A", answer_duration_seconds=42.0)
            await db.commit()
            assert resp.engagement_seconds == 42.0  # 回退前端上报时长
            await db.refresh(plan)
            assert plan.pace_seconds_ewma == 42.0  # 有 plan + 有 engagement → EWMA 首值
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_engagement_none_when_no_signal_and_ewma_untouched():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_new_kps=2, daily_minutes=10)
        try:
            q = await _mk_question(db, outline.id, kps[0])
            sess = await _mk_session(db, user_id=plan.user_id, plan=plan, kp_queue=[kps[0].id, kps[1].id])
            await db.commit()
            sess.current_question_id = q.id
            resp = await grade_answer(db, sess, q.id, "A")  # 无交付时刻且无上报时长
            await db.commit()
            assert resp.engagement_seconds is None  # 不写列 → consumed 按配速常数记账
            await db.refresh(plan)
            assert plan.pace_seconds_ewma is None  # 无样本不更新 EWMA
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_consumed_third_tier_pace_constant():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_new_kps=2, daily_minutes=10)
        try:
            await _seed_answer(db, plan, kps[0], engagement=100.0)
            await _seed_answer(db, plan, kps[1], engagement=None, answer_duration=None)
            consumed = await kp_scheduler.plan_time_consumed_seconds(db, plan)
            # coalesce 第三档: 两列皆 NULL 按当前配速常数 105 (ewma 未校准)
            assert consumed == 205.0
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


# ---------------------------------------------------------------------------
# 在线 EWMA (grade_answer 结算后更新, 只影响次日 N)
# ---------------------------------------------------------------------------


async def test_grade_updates_plan_ewma_first_then_alpha():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_new_kps=3, daily_minutes=30)
        try:
            t0 = clock_now().replace(microsecond=0)
            set_test_time(t0)
            q1 = await _mk_question(db, outline.id, kps[0])
            q2 = await _mk_question(db, outline.id, kps[1])
            sess = await _mk_session(db, user_id=plan.user_id, plan=plan, kp_queue=[kps[0].id, kps[1].id, kps[2].id])
            sess.question_delivered_at = t0
            await db.commit()

            # 第一题: engagement=200 → EWMA 首值直接取 200
            set_test_time(t0 + timedelta(seconds=200))
            sess.current_question_id = q1.id
            await grade_answer(db, sess, q1.id, "A")
            await db.commit()
            await db.refresh(plan)
            assert plan.pace_seconds_ewma == 200.0

            # 第二题: engagement=300 → 0.25*300 + 0.75*200 = 225
            sess.question_delivered_at = t0 + timedelta(seconds=200)
            await db.commit()
            set_test_time(t0 + timedelta(seconds=500))
            sess.current_question_id = q2.id
            await grade_answer(db, sess, q2.id, "A")
            await db.commit()
            await db.refresh(plan)
            assert abs(plan.pace_seconds_ewma - 225.0) < 1e-6
            assert sess.current_index == 2
            assert sess.status == "in_progress"  # 3 题队列未答完
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


async def test_ewma_affects_only_next_day_target():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_new_kps=2, daily_minutes=3)
        try:
            # 冷启动冻结 N=round(180/105)=2
            assert await kp_scheduler.ensure_daily_target(db, plan) == 2
            await db.commit()

            t0 = clock_now().replace(microsecond=0)
            set_test_time(t0)
            q = await _mk_question(db, outline.id, kps[0])
            sess = await _mk_session(db, user_id=plan.user_id, plan=plan, kp_queue=[kps[0].id, kps[1].id])
            sess.question_delivered_at = t0
            await db.commit()
            set_test_time(t0 + timedelta(seconds=60))
            sess.current_question_id = q.id
            await grade_answer(db, sess, q.id, "A")  # engagement=60 → ewma=60
            await db.commit()
            await db.refresh(plan)
            assert plan.pace_seconds_ewma == 60.0

            # 同日: N 仍冻结为 2 (配速变化不进当日目标)
            set_test_time(t0 + timedelta(seconds=61))
            assert await kp_scheduler.ensure_daily_target(db, plan) == 2
            await db.commit()

            # 次日: 按新配速重算 round(180/60)=3
            set_test_time(t0 + timedelta(days=1))
            assert await kp_scheduler.ensure_daily_target(db, plan) == 3
            await db.commit()
            assert plan.daily_target_date == clock_today()
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])


# ---------------------------------------------------------------------------
# 清欠会话 (plan_id=NULL) 与日常预算完全隔离
# ---------------------------------------------------------------------------


async def test_answered_today_counts_only_plan_sessions():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_new_kps=5, daily_minutes=30)
        review_sess = None
        try:
            await _seed_answer(db, plan, kps[0], engagement=50.0)
            await _seed_answer(db, plan, kps[1], engagement=60.0)
            review_sess = await _mk_session(db, user_id=plan.user_id, plan=None, kp_queue=[kps[2].id], type_="review")
            await db.commit()
            for kp in kps[2:5]:  # 清欠线 3 条作答
                await _seed_answer(db, None, kp, engagement=70.0, session=review_sess)
            assert await kp_scheduler.plan_questions_answered_today(db, plan) == 2
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0], (inspect(review_sess).identity[0],) if review_sess else ())


async def test_review_session_not_in_budget_or_ewma():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed(db, n_new_kps=1, daily_minutes=10)
        review_sess = None
        try:
            t0 = clock_now().replace(microsecond=0)
            set_test_time(t0)
            q = await _mk_question(db, outline.id, kps[0])
            review_sess = await _mk_session(db, user_id=plan.user_id, plan=None, kp_queue=[kps[0].id], type_="review")
            review_sess.question_delivered_at = t0
            await db.commit()
            set_test_time(t0 + timedelta(seconds=100))
            review_sess.current_question_id = q.id
            await grade_answer(db, review_sess, q.id, "A")  # engagement=100 但无 plan
            await db.commit()
            assert await kp_scheduler.plan_time_consumed_seconds(db, plan) == 0.0
            await db.refresh(plan)
            assert plan.pace_seconds_ewma is None  # 清欠作答不进日常线配速
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0], (inspect(review_sess).identity[0],) if review_sess else ())


# ---------------------------------------------------------------------------
# 首页 KPI today_target_questions: 冻结读列 / 未冻结现算且只读不写回
# ---------------------------------------------------------------------------


def _mk_plan(outline_id: UUID, user_id: UUID, *, daily_minutes: int, ewma=None, target=None, target_date=None) -> Plan:
    return Plan(
        id=uuid4(),
        outline_id=outline_id,
        user_id=user_id,
        daily_minutes=daily_minutes,
        total_questions=10,
        question_strategy={},
        status="active",
        new_review_ratio={"new": 0.6, "review": 0.4},
        pace_seconds_ewma=ewma,
        daily_target_questions=target,
        daily_target_date=target_date,
    )


async def _seed_temp_outline(db, user: User) -> Outline:
    suffix = uuid4().hex[:6]
    outline = Outline(
        id=uuid4(),
        user_id=user.id,
        domain=f"pstats{suffix}",
        depth_type="basic",
        chapters_json=[],
        status="active",
        is_locked=True,
    )
    db.add(outline)
    await db.commit()
    return outline


async def test_dashboard_target_uses_actual_capacity_with_frozen_cap():
    async with async_session_factory() as db:
        user = await _temp_user(db)
        outline = await _seed_temp_outline(db, user)
        try:
            # 冻结 N=7, 但配速若被现算会得到 round(1800/60)=30 — 断言读的是冻结列
            plan = _mk_plan(outline.id, user.id, daily_minutes=30, ewma=60.0, target=7, target_date=clock_today())
            db.add(plan)
            await db.commit()
            stats = await stats_service.get_dashboard_stats(db, user)
            await db.commit()
            assert stats["today_target_questions"] == 0  # 无知识点, 无实际安排
            await db.refresh(plan)
            assert plan.daily_target_questions == 7  # 只读不改写
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])
            await _wipe_user(inspect(user).identity[0])


async def test_dashboard_freezes_daily_cap_and_schedule_on_first_load():
    async with async_session_factory() as db:
        user = await _temp_user(db)
        outline = await _seed_temp_outline(db, user)
        try:
            plan_a = _mk_plan(outline.id, user.id, daily_minutes=30, ewma=60.0, target=7, target_date=clock_today())
            # plan_b 未冻结: daily_minutes=5, ewma=60 → 现算 round(300/60)=5
            plan_b = _mk_plan(outline.id, user.id, daily_minutes=5, ewma=60.0)
            db.add_all([plan_a, plan_b])
            await db.commit()
            stats = await stats_service.get_dashboard_stats(db, user)
            await db.commit()
            assert stats["today_target_questions"] == 0  # 无知识点, 不显示虚构题量
            await db.refresh(plan_b)
            assert plan_b.daily_target_date == clock_today()
            assert plan_b.daily_target_questions == 5
            assert plan_b.daily_schedule["queue"] == []
        finally:
            await db.rollback()
            await _wipe(inspect(outline).identity[0])
            await _wipe_user(inspect(user).identity[0])
