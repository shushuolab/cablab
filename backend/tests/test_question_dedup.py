"""同日去重块与语义近邻去重 DB 级测试 (question_generator)。

纯渲染函数 render_already_asked_today_block 的空安全/parity 测试见
test_daily_pacing_units.py 与 test_question_requirements.py; 这里测两个 DB 版构建器:
- build_already_asked_today_block: 今日题干 / answered_at 降序 / limit 10 / 跨 KP 与昨日不串
- _semantic_dedup_search: pgvector distance<0.3 标相似 / 无历史兜底文案

全部自播自清(共享库惯例); embedding 打桩, 不打 AI。
时钟钉在本地 12:00 保证"今日/昨日"边界确定。
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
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
from app.services import question_generator
from app.services.question_generator import _semantic_dedup_search, build_already_asked_today_block
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from tests.clock_fixture import set_test_time

pytestmark = pytest.mark.asyncio

_DIM = 2048
_VEC_NEAR = [1.0] + [0.0] * (_DIM - 1)
_VEC_FAR = [0.0, 1.0] + [0.0] * (_DIM - 2)


@pytest_asyncio.fixture(autouse=True)
async def _dispose_pool():
    yield
    await engine.dispose()


def _pin(hour: int = 12):
    tz = ZoneInfo(get_settings().default_timezone)
    t = datetime.now(UTC).astimezone(tz).replace(hour=hour, minute=0, second=0, microsecond=0)
    set_test_time(t)
    return t


async def _seed_env(db, *, n_kps: int = 2):
    alice = (await db.execute(select(User).where(User.username == "alice"))).scalars().one()
    suffix = uuid4().hex[:6]
    outline = Outline(
        id=uuid4(),
        user_id=alice.id,
        domain=f"dedup{suffix}",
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
        daily_minutes=30,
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


async def _seed_qa(db, plan: Plan, kp: KnowledgePoint, *, stem: str, answered_at, embedding=None) -> Question:
    """播一条 会话+题目+作答 (stem 可控, 时刻显式)。"""
    sess = Session(
        id=uuid4(),
        plan_id=plan.id,
        user_id=plan.user_id,
        status="completed",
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
        content_json={"stem": stem, "options": [], "correct_answer": "A"},
        type="choice_single",
        standard_answer="A",
        embedding=embedding,
    )
    db.add(q)
    await db.flush()
    db.add(
        Response(
            id=uuid4(),
            question_id=q.id,
            session_id=sess.id,
            user_answer="A",
            final_verdict="ai_correct",
            mastery_score=80.0,
            answered_at=answered_at,
        )
    )
    await db.commit()
    return q


async def _seed_question_only(db, outline: Outline, kp: KnowledgePoint, *, stem: str, embedding=None) -> Question:
    q = Question(
        id=uuid4(),
        outline_id=outline.id,
        kp_id=kp.id,
        content_json={"stem": stem, "options": [], "correct_answer": "A"},
        type="choice_single",
        standard_answer="A",
        embedding=embedding,
    )
    db.add(q)
    await db.commit()
    return q


# ---------------------------------------------------------------------------
# build_already_asked_today_block — 今日题干, answered_at 降序, limit 10
# ---------------------------------------------------------------------------


async def test_already_asked_today_stems_desc():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed_env(db)
        try:
            t = _pin()
            kp = kps[0]
            await _seed_qa(db, plan, kp, stem="q-3h", answered_at=t - timedelta(hours=3))
            await _seed_qa(db, plan, kp, stem="q-2h", answered_at=t - timedelta(hours=2))
            await _seed_qa(db, plan, kp, stem="q-1h", answered_at=t - timedelta(hours=1))
            block = await build_already_asked_today_block(db, kp.id)
            assert "<already_asked_today>" in block
            # 新→旧降序 (最近的题对模型约束最强, 排最前)
            assert block.index("q-1h") < block.index("q-2h") < block.index("q-3h")
        finally:
            await _wipe(outline.id)


async def test_already_asked_today_limit_10():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed_env(db)
        try:
            t = _pin()
            kp = kps[0]
            # 12 题, i=1 最新 (4 分钟前), i=12 最旧 (48 分钟前) — 全部落在今日
            for i in range(1, 13):
                await _seed_qa(db, plan, kp, stem=f"stem-{i:02d}", answered_at=t - timedelta(minutes=4 * i))
            block = await build_already_asked_today_block(db, kp.id)
            for i in range(1, 11):
                assert f"stem-{i:02d}" in block
            assert "stem-11" not in block  # 只保留最新 10 条
            assert "stem-12" not in block
        finally:
            await _wipe(outline.id)


async def test_already_asked_no_cross_kp_no_yesterday():
    async with async_session_factory() as db:
        _alice, outline, plan, kps = await _seed_env(db, n_kps=2)
        try:
            t = _pin()
            kp_a, kp_b = kps
            await _seed_qa(db, plan, kp_a, stem="today-A", answered_at=t - timedelta(hours=1))
            await _seed_qa(db, plan, kp_b, stem="other-B", answered_at=t - timedelta(hours=1))
            await _seed_qa(db, plan, kp_a, stem="old-A", answered_at=t - timedelta(days=1))
            block = await build_already_asked_today_block(db, kp_a.id)
            assert "today-A" in block
            assert "other-B" not in block  # 跨 KP 不串
            assert "old-A" not in block  # 昨日不算"今天已出"
        finally:
            await _wipe(outline.id)


async def test_already_asked_empty_returns_blank():
    async with async_session_factory() as db:
        _alice, outline, _plan, kps = await _seed_env(db)
        try:
            _pin()
            assert await build_already_asked_today_block(db, kps[0].id) == ""  # 空安全逐字节中性
        finally:
            await _wipe(outline.id)


# ---------------------------------------------------------------------------
# _semantic_dedup_search — pgvector 近邻 top-10, distance<0.3 标相似
# ---------------------------------------------------------------------------


async def test_semantic_dedup_marks_similar_below_0_3(monkeypatch):
    async with async_session_factory() as db:
        _alice, outline, _plan, kps = await _seed_env(db)
        try:
            kp = kps[0]
            await _seed_question_only(db, outline, kp, stem="near-q", embedding=_VEC_NEAR)
            await _seed_question_only(db, outline, kp, stem="far-q", embedding=_VEC_FAR)
            # embedding 打桩: 查询向量 = near → 距离 0.0; far 为正交向量 → 距离 1.0
            calls: list[str] = []

            async def _fake_embedding(_db: AsyncSession, text: str):
                calls.append(text)
                return list(_VEC_NEAR)

            monkeypatch.setattr(question_generator, "resolve_and_call_ai_embedding", _fake_embedding)
            out = await _semantic_dedup_search(db, kp.id, "some query text")
            assert calls == ["some query text"]
            lines = out.splitlines()
            assert lines[0] == "- [相似, distance=0.00] near-q"  # distance<0.3 → 标相似, 近的在前
            assert lines[1] == "- far-q"  # 远题保留但不标注
            assert "相似" in lines[0] and "相似" not in lines[1]
        finally:
            await _wipe(outline.id)


async def test_semantic_dedup_no_history_text(monkeypatch):
    async with async_session_factory() as db:
        _alice, outline, _plan, kps = await _seed_env(db)
        try:
            kp = kps[0]
            # 有题但无 embedding → WHERE embedding IS NOT NULL 过滤后为空
            await _seed_question_only(db, outline, kp, stem="no-emb-q", embedding=None)

            async def _fake_embedding(_db, _text):
                return list(_VEC_NEAR)

            monkeypatch.setattr(question_generator, "resolve_and_call_ai_embedding", _fake_embedding)
            out = await _semantic_dedup_search(db, kp.id, "q")
            assert out == "该知识点暂无历史题目。"
        finally:
            await _wipe(outline.id)
