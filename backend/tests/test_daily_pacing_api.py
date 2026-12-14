"""daily pacing HTTP 全链路测试: 建会话 → 出题交付 → 答题记账 → 自动结算 → 停机/放行
→ 跨天重冻结 → daily-queue/reduce 口径 → 清欠隔离。

出题、小结与解析使用模拟响应，答题耗时由测试时钟控制。
服务层直调测试见 test_daily_pacing_session.py; 分带见 test_daily_pacing_bands.py。
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from app.core.clock import now as clock_now
from app.core.clock import today as clock_today
from app.core.config import get_settings
from app.core.database import async_session_factory, engine
from app.main import app
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.question import Question
from app.models.response import Response
from app.models.review_schedule import ReviewSchedule
from app.models.session import Session
from app.models.user import User
from app.services import question_generator, summary_service
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, update

from tests.clock_fixture import set_test_time

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture(autouse=True)
async def _dispose_pool():
    yield
    await engine.dispose()


def _pin(offset_days: int = 0, hour: int = 12):
    """将测试时钟设为指定日期的本地整点。"""
    tz = ZoneInfo(get_settings().default_timezone)
    t = datetime.now(UTC).astimezone(tz).replace(hour=hour, minute=0, second=0, microsecond=0)
    t += timedelta(days=offset_days)
    set_test_time(t)
    return t


async def _ensure_auth(client: AsyncClient) -> dict:
    """获取测试账号的登录令牌。"""
    resp = await client.post("/api/v1/auth/login", json={"username": "alice", "password": "123456"})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _seed_plan(db, *, n_kps: int, daily_minutes: int):
    alice = (await db.execute(select(User).where(User.username == "alice"))).scalars().one()
    suffix = uuid4().hex[:6]
    outline = Outline(
        id=uuid4(),
        user_id=alice.id,
        domain=f"papi{suffix}",
        depth_type="basic",
        chapters_json=[],
        status="active",
        is_locked=True,
    )
    db.add(outline)
    await db.flush()
    kps = []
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


async def _wipe(outline_id: UUID, session_ids: list[UUID]):
    async with async_session_factory() as db:
        q_ids = select(Question.id).where(Question.outline_id == outline_id)
        await db.execute(delete(Response).where(Response.question_id.in_(q_ids)))
        plan_sess = select(Session.id).where(Session.plan_id.in_(select(Plan.id).where(Plan.outline_id == outline_id)))
        await db.execute(delete(Response).where(Response.session_id.in_(plan_sess)))
        if session_ids:
            # 清欠会话 plan_id=NULL, 不在 plan_sess 覆盖范围内 → 按显式 id 删
            await db.execute(delete(Response).where(Response.session_id.in_(session_ids)))
        await db.execute(
            update(Session)
            .where(Session.id.in_(plan_sess))
            .values(current_question_id=None, pre_generated_question_id=None)
        )
        if session_ids:
            await db.execute(
                update(Session)
                .where(Session.id.in_(session_ids))
                .values(current_question_id=None, pre_generated_question_id=None)
            )
        await db.execute(delete(Session).where(Session.id.in_(plan_sess)))
        if session_ids:
            await db.execute(delete(Session).where(Session.id.in_(session_ids)))
        await db.execute(delete(Question).where(Question.outline_id == outline_id))
        await db.execute(delete(ReviewSchedule).where(ReviewSchedule.outline_id == outline_id))
        await db.execute(delete(Plan).where(Plan.outline_id == outline_id))
        await db.execute(delete(KnowledgePoint).where(KnowledgePoint.outline_id == outline_id))
        await db.execute(delete(Outline).where(Outline.id == outline_id))
        await db.commit()


async def _fake_generate(
    db,
    kp_id,
    user_id,
    strategy=None,
    *,
    activity_key=None,
    session_id=None,
    review_strength=None,
    generation_operation_id=None,
):
    """出题桩: 直接落库单选题 (镜像 test_review_session.py 形态)。"""
    outline_id = (await db.execute(select(KnowledgePoint.outline_id).where(KnowledgePoint.id == kp_id))).scalar_one()
    q = Question(
        id=uuid4(),
        generation_operation_id=generation_operation_id,
        explanation="条件说明与答案一致。",
        explanation_status="ready",
        outline_id=outline_id,
        kp_id=kp_id,
        content_json={
            "stem": f"stub-{uuid4().hex[:6]}",
            "options": [{"label": "A", "text": "a"}, {"label": "B", "text": "b"}],
        },
        type="choice_single",
        standard_answer="A",
    )
    db.add(q)
    await db.flush()
    return q


@pytest.fixture(autouse=True)
def _stub_ai(monkeypatch):
    """桩三件套: 出题 + 会话小结调度 (fire-and-forget 真 AI, 隔离外部请求和竞态)。

    解析生成 (schedule_explanation_generation) 只在真 generate_question 内部触发,
    出题被整体替换后天然不会调度。
    """
    monkeypatch.setattr(question_generator, "generate_question", _fake_generate)
    monkeypatch.setattr(summary_service, "schedule_summary_generation", lambda *a, **k: None)


async def _db_obj(model, obj_id):
    async with async_session_factory() as db:
        return (await db.execute(select(model).where(model.id == obj_id))).scalar_one()


async def _next_question(client, headers, sid):
    resp = await client.get(f"/api/v1/sessions/{sid}/next-question-poll", headers=headers)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["status"] is None, data
    return data


async def _answer(client, headers, sid, question_id, *, answer="A"):
    resp = await client.post(
        f"/api/v1/sessions/{sid}/answer",
        json={"question_id": str(question_id), "user_answer": answer, "is_give_up": False},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_home_allocation_with_repeated_kp_survives_wrong_answer_and_finishes():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        headers = await _ensure_auth(client)
        async with async_session_factory() as db:
            _, outline, plan, _ = await _seed_plan(db, n_kps=2, daily_minutes=5)  # N=3, 必有一个点重复
        sid = None
        try:
            moment = _pin()
            url = f"/api/v1/plans/{plan.id}/daily-queue"
            preview = (await client.get(url, headers=headers)).json()
            assert preview["total"] == 3
            allocation = [item["kp_id"] for item in preview["queue"]]
            assert len(set(allocation)) == 2
            frozen = (await _db_obj(Plan, plan.id)).daily_schedule
            response = await client.post("/api/v1/sessions", json={"plan_id": str(plan.id)}, headers=headers)
            assert response.status_code == 200, response.text
            sid = UUID(response.json()["id"])
            questions = []
            for index, kp_id in enumerate(allocation):
                question = await _next_question(client, headers, sid)
                assert question["kp_id"] == kp_id
                questions.append(question["question_id"])
                set_test_time(moment + timedelta(seconds=20 * (index + 1)))
                grade = await _answer(client, headers, sid, question["question_id"], answer="B" if index == 0 else "A")
                assert grade["session_completed"] is (index == 2)
                assert (await _db_obj(Plan, plan.id)).daily_schedule == frozen
                remaining = (await client.get(url, headers=headers)).json()
                assert [item["kp_id"] for item in remaining["queue"]] == allocation[index + 1 :]
                assert all(item["is_new"] for item in remaining["queue"])
            assert len(set(questions)) == 3  # 重复知识点生成独立题目
            today = (await client.get(f"/api/v1/stats/plans/{plan.id}/today", headers=headers)).json()
            assert today["answered"] == today["new_count"] == 3
            assert today["review_count"] == 0
            response = await client.post("/api/v1/sessions", json={"plan_id": str(plan.id)}, headers=headers)
            assert response.status_code == 409  # 首题答错也不会在完成后追加
        finally:
            await _wipe(outline.id, [sid] if sid else [])


# ---------------------------------------------------------------------------
# 全天流程: N 冻结 → 交付记账 → 答满结算 → 再建 409
# ---------------------------------------------------------------------------


async def test_api_full_day_flow_and_409():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        headers = await _ensure_auth(client)  # 先登录(真实时间), 再钉钟
        async with async_session_factory() as db:
            _alice, outline, plan, kps = await _seed_plan(db, n_kps=3, daily_minutes=3)  # N=round(180/105)=2
        sid = None
        try:
            t0 = _pin()
            # 1) 建会话: 队列=今日目标 2 题, N 冻结落库
            resp = await client.post("/api/v1/sessions", json={"plan_id": str(plan.id)}, headers=headers)
            assert resp.status_code == 200, resp.text
            body = resp.json()
            sid = UUID(body["id"])
            assert body["total_questions"] == 2
            assert body["current_index"] == 0
            assert body["status"] == "in_progress"
            assert body["overview"]["new_count"] == 2
            assert body["overview"]["review_count"] == 0
            assert body["overview"]["estimated_minutes"] == 4  # round(2*105/60)=round(3.5)=4, 与首页「预计」同源保底 1
            plan_row = await _db_obj(Plan, plan.id)
            assert plan_row.daily_target_date == clock_today()
            assert plan_row.daily_target_questions == 2

            # 2) 交付: question_delivered_at 已 commit 落库 (_mark_delivered 死锁红线)
            q1 = await _next_question(client, headers, sid)
            assert q1["question_index"] == 1 and q1["total_questions"] == 2
            assert q1["kp_id"] == str(kps[0].id)
            sess_row = await _db_obj(Session, sid)
            assert sess_row.question_delivered_at is not None

            # 3) 20s 后答题: engagement 精确记账, EWMA 首值
            set_test_time(t0 + timedelta(seconds=20))
            g1 = await _answer(client, headers, sid, q1["question_id"])
            assert g1["is_correct"] is True
            assert g1["current_index"] == 1
            assert g1["session_completed"] is False
            plan_row = await _db_obj(Plan, plan.id)
            assert plan_row.pace_seconds_ewma == 20.0
            resp_row = await _db_obj(Response, UUID(g1["response_id"]))
            assert resp_row.engagement_seconds == 20.0

            # 4) 第二题: 交付于 t0+20, 30s 后提交 → 会话自动结算
            q2 = await _next_question(client, headers, sid)
            assert q2["kp_id"] == str(kps[1].id)
            set_test_time(t0 + timedelta(seconds=50))
            g2 = await _answer(client, headers, sid, q2["question_id"])
            assert g2["session_completed"] is True
            assert g2["current_index"] == 2
            sess_row = await _db_obj(Session, sid)
            assert sess_row.status == "completed"
            assert sess_row.summary_status == "pending"
            plan_row = await _db_obj(Plan, plan.id)
            assert plan_row.pace_seconds_ewma == pytest.approx(0.25 * 30 + 0.75 * 20)  # 22.5
            assert plan_row.daily_target_questions == 2  # 日内冻结不动

            # 5) 答满 N 且无保底债 → 再建 409
            resp = await client.post("/api/v1/sessions", json={"plan_id": str(plan.id)}, headers=headers)
            assert resp.status_code == 409
            assert "今日学习目标已完成" in resp.json()["detail"]
        finally:
            await _wipe(outline.id, [sid] if sid else [])


# ---------------------------------------------------------------------------
# 目标完成后即使有新增到期复习, 也不追加会话
# ---------------------------------------------------------------------------


async def test_api_no_extra_session_after_target():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        headers = await _ensure_auth(client)
        async with async_session_factory() as db:
            _alice, outline, plan, kps = await _seed_plan(db, n_kps=2, daily_minutes=1)  # N=1
        sids: list[UUID] = []
        try:
            t0 = _pin()
            resp = await client.post("/api/v1/sessions", json={"plan_id": str(plan.id)}, headers=headers)
            assert resp.status_code == 200, resp.text
            sid = UUID(resp.json()["id"])
            sids.append(sid)
            assert resp.json()["total_questions"] == 1

            q = await _next_question(client, headers, sid)
            set_test_time(t0 + timedelta(seconds=20))
            g = await _answer(client, headers, sid, q["question_id"])
            assert g["session_completed"] is True  # 答满 N=1

            # 制造今日到点的复习任务, 目标完成后仍不追加题目
            async with async_session_factory() as db:
                db.add(
                    ReviewSchedule(
                        id=uuid4(),
                        outline_id=outline.id,
                        kp_id=kps[1].id,
                        user_id=plan.user_id,
                        next_review_at=clock_now(),
                        interval_days=1,
                        completed_count=0,
                        status="pending",
                    )
                )
                await db.commit()

            resp = await client.post("/api/v1/sessions", json={"plan_id": str(plan.id)}, headers=headers)
            assert resp.status_code == 409, resp.text
            assert "今日学习目标已完成" in resp.json()["detail"]
            queue_resp = await client.get(f"/api/v1/plans/{plan.id}/daily-queue", headers=headers)
            assert queue_resp.status_code == 200, queue_resp.text
            assert queue_resp.json()["total"] == 0
        finally:
            await _wipe(outline.id, sids)


# ---------------------------------------------------------------------------
# 跨天: 新会话 + N 按昨日实测配速(EWMA)重冻结
# ---------------------------------------------------------------------------


async def test_api_cross_day_refreeze():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        headers = await _ensure_auth(client)
        async with async_session_factory() as db:
            _alice, outline, plan, _kps = await _seed_plan(db, n_kps=6, daily_minutes=3)  # 日1 N=2
        sids: list[UUID] = []
        try:
            t0 = _pin()
            resp = await client.post("/api/v1/sessions", json={"plan_id": str(plan.id)}, headers=headers)
            sid1 = UUID(resp.json()["id"])
            sids.append(sid1)
            assert resp.json()["total_questions"] == 2

            # 日1 答两题: engagement 40 / 60 → ewma = 0.25*60+0.75*40 = 45
            q = await _next_question(client, headers, sid1)
            set_test_time(t0 + timedelta(seconds=40))
            await _answer(client, headers, sid1, q["question_id"])
            q = await _next_question(client, headers, sid1)
            set_test_time(t0 + timedelta(seconds=100))
            g = await _answer(client, headers, sid1, q["question_id"])
            assert g["session_completed"] is True
            plan_row = await _db_obj(Plan, plan.id)
            assert plan_row.pace_seconds_ewma == pytest.approx(45.0)

            # 日2: 新会话, N 重冻结 = round(180/45) = 4 (EWMA 只影响次日)
            set_test_time(t0 + timedelta(days=1))
            resp = await client.post("/api/v1/sessions", json={"plan_id": str(plan.id)}, headers=headers)
            assert resp.status_code == 200, resp.text
            sid2 = UUID(resp.json()["id"])
            sids.append(sid2)
            assert sid2 != sid1
            assert resp.json()["total_questions"] == 4
            plan_row = await _db_obj(Plan, plan.id)
            assert plan_row.daily_target_date == clock_today()  # 测试时钟的下一天
            assert plan_row.daily_target_questions == 4
        finally:
            await _wipe(outline.id, sids)


# ---------------------------------------------------------------------------
# daily-queue 预览 + reduce 尾裁 (HTTP 面)
# ---------------------------------------------------------------------------


async def test_api_daily_queue_and_reduce():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        headers = await _ensure_auth(client)
        async with async_session_factory() as db:
            _alice, outline, plan, kps = await _seed_plan(
                db, n_kps=4, daily_minutes=10
            )  # N=6 → 4 个新点可预排重复, 队列 6
        sids: list[UUID] = []
        try:
            _pin()
            # 无会话预览: 与建队等价 + 分钟口径
            resp = await client.get(f"/api/v1/plans/{plan.id}/daily-queue", headers=headers)
            assert resp.status_code == 200, resp.text
            data = resp.json()
            assert data["total"] == 6
            assert data["remaining_minutes"] == 10  # 无作答 → 预算未耗
            assert data["estimated_minutes"] == 10  # round(6*105/60)
            assert [it["kp_id"] for it in data["queue"]] == [str(k.id) for k in kps] + [str(k.id) for k in kps[:2]]
            assert all(it["is_new"] for it in data["queue"])

            # 建会话后预览 = 剩余队列切片
            resp = await client.post("/api/v1/sessions", json={"plan_id": str(plan.id)}, headers=headers)
            sid = UUID(resp.json()["id"])
            sids.append(sid)
            assert resp.json()["total_questions"] == 6
            data = (await client.get(f"/api/v1/plans/{plan.id}/daily-queue", headers=headers)).json()
            assert data["total"] == 6  # current_index=0 → 全队列

            # reduce: 纯尾裁 1 题
            resp = await client.post(f"/api/v1/plans/{plan.id}/reduce", json={"reduce_by": 1}, headers=headers)
            assert resp.status_code == 200, resp.text
            r = resp.json()
            assert r["original_total"] == 6 and r["new_total"] == 5 and r["cut_count"] == 1
            assert r["cut_kp_ids"] == [str(kps[1].id)]
            data = (await client.get(f"/api/v1/plans/{plan.id}/daily-queue", headers=headers)).json()
            assert data["total"] == 5

            # 请求体校验: reduce_by ∈ [1, 20]
            resp = await client.post(f"/api/v1/plans/{plan.id}/reduce", json={"reduce_by": 0}, headers=headers)
            assert resp.status_code == 422
            resp = await client.post(f"/api/v1/plans/{plan.id}/reduce", json={"reduce_by": 21}, headers=headers)
            assert resp.status_code == 422

            # 答完剩余 5 题 → 会话结算 → reduce 409
            for _ in range(5):
                q = await _next_question(client, headers, sid)
                g = await _answer(client, headers, sid, q["question_id"])
            assert g["session_completed"] is True
            resp = await client.post(f"/api/v1/plans/{plan.id}/reduce", json={"reduce_by": 1}, headers=headers)
            assert resp.status_code == 409
        finally:
            await _wipe(outline.id, sids)


# ---------------------------------------------------------------------------
# 昨日遗留: 预览模拟 carry-over 不归档, 创建才归档
# ---------------------------------------------------------------------------


async def test_api_yesterday_carry_over_preview_then_create():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        headers = await _ensure_auth(client)
        async with async_session_factory() as db:
            _alice, outline, plan, kps = await _seed_plan(db, n_kps=3, daily_minutes=5)  # N=3
        sids: list[UUID] = []
        try:
            # 昨日: 建会话答 1 题后中断
            t_y = _pin(offset_days=-1)
            resp = await client.post("/api/v1/sessions", json={"plan_id": str(plan.id)}, headers=headers)
            assert resp.status_code == 200, resp.text
            sid_old = UUID(resp.json()["id"])
            sids.append(sid_old)
            assert resp.json()["total_questions"] == 3
            q = await _next_question(client, headers, sid_old)
            set_test_time(t_y + timedelta(seconds=20))
            await _answer(client, headers, sid_old, q["question_id"])  # engagement=20 → ewma=20

            # 今日: 预览 = 模拟 carry-over 重建 (k1,k2 打头 + 昨日已答的 k0 今日到点进保底)
            _pin(offset_days=0)
            data = (await client.get(f"/api/v1/plans/{plan.id}/daily-queue", headers=headers)).json()
            assert [it["kp_id"] for it in data["queue"]][:2] == [str(kps[1].id), str(kps[2].id)]
            assert data["queue"][2]["kp_id"] == str(kps[0].id)
            assert data["total"] == 3
            old = await _db_obj(Session, sid_old)
            assert old.status == "in_progress"  # 预览不归档旧会话

            # 创建: 旧会话归档, 新会话 carry 保序打头; N 按 clamp 后配速(30)重冻结 =10
            resp = await client.post("/api/v1/sessions", json={"plan_id": str(plan.id)}, headers=headers)
            assert resp.status_code == 200, resp.text
            sid_new = UUID(resp.json()["id"])
            sids.append(sid_new)
            assert sid_new != sid_old
            assert resp.json()["total_questions"] == 3  # 只有 3 个 KP 候选
            old = await _db_obj(Session, sid_old)
            assert old.status == "completed" and old.ended_at is not None
            new = await _db_obj(Session, sid_new)
            assert new.kp_queue[:2] == [str(kps[1].id), str(kps[2].id)]
            assert new.budget_flexible_from == 3  # carry(2) + due(1) 全保底
            plan_row = await _db_obj(Plan, plan.id)
            assert plan_row.daily_target_date == clock_today()
            # ewma=20 → pace clamp 下限 30 → N = round(300/30) = 10
            assert plan_row.daily_target_questions == 10
        finally:
            await _wipe(outline.id, sids)


# ---------------------------------------------------------------------------
# 清欠会话完全隔离于日常预算
# ---------------------------------------------------------------------------


async def test_api_review_session_outside_budget():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        headers = await _ensure_auth(client)
        async with async_session_factory() as db:
            _alice, outline, plan, kps = await _seed_plan(db, n_kps=1, daily_minutes=10)
        sids: list[UUID] = []
        try:
            t0 = _pin()
            before = (await client.get(f"/api/v1/plans/{plan.id}/daily-queue", headers=headers)).json()
            assert before["remaining_minutes"] == 10

            # 针对练习式清欠会话 (kp_id 定向, 队列=[该 KP], 不依赖全局债池)
            resp = await client.post("/api/v1/sessions/review", json={"kp_id": str(kps[0].id)}, headers=headers)
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["type"] == "review" and body["plan_id"] is None
            sid = UUID(body["id"])
            sids.append(sid)

            q = await _next_question(client, headers, sid)
            set_test_time(t0 + timedelta(seconds=25))
            g = await _answer(client, headers, sid, q["question_id"])
            assert g["session_completed"] is True

            # 日常预算与配速完全不受清欠作答影响
            after = (await client.get(f"/api/v1/plans/{plan.id}/daily-queue", headers=headers)).json()
            assert after["remaining_minutes"] == 10
            plan_row = await _db_obj(Plan, plan.id)
            assert plan_row.pace_seconds_ewma is None
        finally:
            await _wipe(outline.id, sids)
