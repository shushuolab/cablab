"""agent-activity 轮询端点测试 (引导创建 / 问一问)。

种子最小归属链 (draft 与 dispute->response->session->plan->outline),
验证: 无活动时返回 null、注册表登记后返回工具名、非归属者 403/404。
注册表是进程内内存态, ASGI 测试客户端与应用同进程, 可直接读写。
"""

from uuid import uuid4

import pytest
import pytest_asyncio
from app.core.clock import now as clock_now
from app.core.database import async_session_factory, engine
from app.main import app
from app.models.dispute import Dispute
from app.models.guided_outline import GuidedOutlineDraft
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.question import Question
from app.models.response import Response
from app.models.session import Session
from app.models.user import User
from app.services import agent_activity
from app.services.agent_activity import make_activity_key
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

_TAG = "activity-api-test"


@pytest_asyncio.fixture(autouse=True)
async def _dispose_pool():
    yield
    await engine.dispose()


@pytest.fixture(autouse=True)
def _clear_registry():
    agent_activity._activity.clear()
    yield
    agent_activity._activity.clear()


async def _purge():
    async with async_session_factory() as db:
        users = (await db.execute(select(User.id).where(User.username.in_(["alice", "bob"])))).scalars().all()
        await db.execute(delete(GuidedOutlineDraft).where(GuidedOutlineDraft.user_id.in_(users)))
        tagged = select(Outline.id).where(Outline.domain == _TAG)
        qids = select(Question.id).where(Question.outline_id.in_(tagged))
        rids = select(Response.id).where(Response.question_id.in_(qids))
        await db.execute(delete(Dispute).where(Dispute.response_id.in_(rids)))
        await db.execute(delete(Response).where(Response.id.in_(rids)))
        await db.execute(delete(Question).where(Question.id.in_(qids)))
        pids = select(Plan.id).where(Plan.outline_id.in_(tagged))
        await db.execute(delete(Session).where(Session.plan_id.in_(pids)))
        await db.execute(delete(Plan).where(Plan.id.in_(pids)))
        await db.execute(delete(KnowledgePoint).where(KnowledgePoint.outline_id.in_(tagged)))
        await db.execute(delete(Outline).where(Outline.id.in_(tagged)))
        await db.commit()


@pytest_asyncio.fixture
async def seeded():
    await _purge()
    async with async_session_factory() as db:
        alice = (await db.execute(select(User).where(User.username == "alice"))).scalar_one()
        outline = Outline(id=uuid4(), user_id=alice.id, domain=_TAG)
        db.add(outline)
        await db.flush()
        kp = KnowledgePoint(id=uuid4(), outline_id=outline.id, title="T", chapter_index=0, order_index=0)
        plan = Plan(id=uuid4(), outline_id=outline.id, user_id=alice.id, daily_minutes=30)
        db.add_all([kp, plan])
        await db.flush()
        session = Session(id=uuid4(), plan_id=plan.id, user_id=alice.id, kp_queue=[])
        db.add(session)
        await db.flush()
        question = Question(
            id=uuid4(),
            outline_id=outline.id,
            kp_id=kp.id,
            type="choice_single",
            content_json={
                "stem": "s",
                "options": [{"label": "A", "text": "a"}, {"label": "B", "text": "b"}],
                "correct_answer": "A",
            },
            standard_answer="A",
        )
        db.add(question)
        await db.flush()
        resp = Response(
            id=uuid4(),
            question_id=question.id,
            session_id=session.id,
            user_answer="B",
            final_verdict="ai_incorrect",
            answered_at=clock_now(),
        )
        db.add(resp)
        await db.flush()
        dispute = Dispute(id=uuid4(), response_id=resp.id, dialogue_json=[])
        draft = GuidedOutlineDraft(user_id=alice.id, status="active", domain=_TAG)
        db.add_all([dispute, draft])
        await db.commit()
        yield {"draft_id": draft.id, "dispute_id": dispute.id, "session_id": session.id}
    await _purge()


async def _make_auth_client(username: str) -> AsyncClient:
    """已登录的 ASGI 客户端 (调用方负责 aclose)。"""
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    r = await client.post("/api/v1/auth/login", json={"username": username, "password": "123456"})
    assert r.status_code == 200, r.text
    client.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
    return client


@pytest_asyncio.fixture
async def alice_client():
    client = await _make_auth_client("alice")
    yield client
    await client.aclose()


@pytest_asyncio.fixture
async def bob_client():
    client = await _make_auth_client("bob")
    yield client
    await client.aclose()


@pytest.mark.asyncio
async def test_guided_activity_endpoint(seeded, alice_client):
    url = f"/api/v1/outlines/guided/{seeded['draft_id']}/agent-activity"
    r = await alice_client.get(url)
    assert r.status_code == 200
    assert r.json() == {"activity": None}

    agent_activity.mark_tool_start(make_activity_key("guided", seeded["draft_id"]), "web_search")
    r = await alice_client.get(url)
    assert r.json() == {"activity": "web_search"}

    agent_activity.mark_tool_start(make_activity_key("guided", seeded["draft_id"]), "web_fetch")
    r = await alice_client.get(url)
    assert r.json() == {"activity": "web_fetch"}

    agent_activity.clear_activity(make_activity_key("guided", seeded["draft_id"]))
    r = await alice_client.get(url)
    assert r.json() == {"activity": None}


@pytest.mark.asyncio
async def test_dispute_activity_endpoint(seeded, alice_client):
    url = f"/api/v1/disputes/{seeded['dispute_id']}/agent-activity"
    r = await alice_client.get(url)
    assert r.status_code == 200
    assert r.json() == {"activity": None}

    agent_activity.mark_tool_start(make_activity_key("dispute", seeded["dispute_id"]), "web_fetch")
    r = await alice_client.get(url)
    assert r.json() == {"activity": "web_fetch"}


@pytest.mark.asyncio
async def test_session_question_activity_endpoint(seeded, alice_client):
    url = f"/api/v1/sessions/{seeded['session_id']}/agent-activity"
    r = await alice_client.get(url)
    assert r.status_code == 200
    assert r.json() == {"activity": None}

    key = make_activity_key("question", seeded["session_id"])
    agent_activity.mark_tool_start(key, "web_search")
    r = await alice_client.get(url)
    assert r.json() == {"activity": "web_search"}

    agent_activity.mark_tool_start(key, "web_fetch")
    r = await alice_client.get(url)
    assert r.json() == {"activity": "web_fetch"}

    agent_activity.clear_activity(key)
    r = await alice_client.get(url)
    assert r.json() == {"activity": None}


@pytest.mark.asyncio
async def test_activity_endpoints_ownership(seeded, bob_client):
    r = await bob_client.get(f"/api/v1/outlines/guided/{seeded['draft_id']}/agent-activity")
    assert r.status_code == 403
    r = await bob_client.get(f"/api/v1/disputes/{seeded['dispute_id']}/agent-activity")
    assert r.status_code == 403
    r = await bob_client.get(f"/api/v1/sessions/{seeded['session_id']}/agent-activity")
    assert r.status_code == 403
    # 不存在的 id -> 404
    r = await bob_client.get(f"/api/v1/outlines/guided/{uuid4()}/agent-activity")
    assert r.status_code == 404
    r = await bob_client.get(f"/api/v1/disputes/{uuid4()}/agent-activity")
    assert r.status_code == 404
    r = await bob_client.get(f"/api/v1/sessions/{uuid4()}/agent-activity")
    assert r.status_code == 404
