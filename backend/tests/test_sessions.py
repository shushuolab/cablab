"""Tests for Session and Grading API endpoints with real AI calls."""

from uuid import uuid4

import pytest
import pytest_asyncio
from app.core.clock import now as clock_now
from app.core.database import async_session_factory, engine
from app.main import app
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.session import Session
from app.models.user import User
from app.services import outline_service
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select


@pytest_asyncio.fixture(autouse=True)
async def _reset_outline_state():
    """每个测试前清空 alice 的大纲状态，隔离各用例的数据。"""
    async with async_session_factory() as db:
        result = await db.execute(select(User).where(User.username == "alice"))
        alice = result.scalar_one()
        outlines_result = await db.execute(select(Outline.id).where(Outline.user_id == alice.id))
        for (outline_id,) in outlines_result.all():
            await outline_service.delete_outline(db, outline_id, alice.id, preserve_history=False)
        await db.refresh(alice)
        await db.commit()


async def _ensure_auth(client: AsyncClient) -> None:
    """首次调用时登录并设置认证头(后续请求复用同一 client)。"""
    if "Authorization" in client.headers:
        return
    resp = await client.post("/api/v1/auth/login", json={"username": "alice", "password": "123456"})
    assert resp.status_code == 200, resp.text
    client.headers["Authorization"] = f"Bearer {resp.json()['access_token']}"


async def _create_confirmed_outline(client: AsyncClient, domain: str = "Python") -> str:
    """ORM 直接播种一条 active+locked 大纲及知识点, 返回 outline_id。

    旧 wizard 创建流程(create/generate/confirm + 真实 AI 等待)已删除;
    计划/会话只要求大纲存在且有知识点。
    """
    await _ensure_auth(client)
    async with async_session_factory() as db:
        alice = (await db.execute(select(User).where(User.username == "alice"))).scalar_one()
        outline_id = uuid4()
        kp_uuids = [uuid4() for _ in range(3)]
        kp_ids = [str(kp) for kp in kp_uuids]
        db.add(
            Outline(
                id=outline_id,
                user_id=alice.id,
                domain=domain,
                depth_type="fundamental",
                chapters_json=[{"title": f"{domain} 第一章", "description": "播种章节", "children": kp_ids}],
                status="active",
                is_locked=True,
            )
        )
        await db.flush()
        for i, kp_uuid in enumerate(kp_uuids):
            db.add(
                KnowledgePoint(
                    id=kp_uuid,
                    outline_id=outline_id,
                    chapter_index=0,
                    title=f"{domain} 知识点 {i + 1}",
                    description=f"{domain} 播种知识点, 供会话测试",
                    order_index=i,
                    question_context={"core_concepts": [f"概念 {i + 1}"], "key_terms": [], "common_misconceptions": []},
                )
            )
        await db.commit()
    return str(outline_id)


async def _create_plan(client: AsyncClient, domain: str = "Python") -> str:
    """Helper: create a confirmed outline + plan, returning plan ID."""
    outline_id = await _create_confirmed_outline(client, domain)
    resp = await client.post(
        "/api/v1/plans/generate",
        json={"request_id": str(uuid4()), "outline_id": outline_id, "daily_minutes": 30},
    )
    return resp.json()["plan"]["id"]


@pytest_asyncio.fixture(autouse=True)
async def _dispose_pool():
    yield
    await engine.dispose()


@pytest.mark.asyncio
async def test_create_session():
    """Create a session for a plan and verify the response."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        plan_id = await _create_plan(client, "JavaScript")

        resp = await client.post("/api/v1/sessions", json={"plan_id": plan_id})
        assert resp.status_code == 200
        data = resp.json()
        assert data["plan_id"] == plan_id
        assert data["status"] == "in_progress"
        assert data["type"] == "normal"
        assert data["total_questions"] >= 0
        assert data["current_index"] == 0


@pytest.mark.asyncio
async def test_get_session():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        plan_id = await _create_plan(client, "TypeScript")

        resp = await client.post("/api/v1/sessions", json={"plan_id": plan_id})
        session_id = resp.json()["id"]

        resp = await client.get(f"/api/v1/sessions/{session_id}")
        assert resp.status_code == 200
        assert resp.json()["id"] == session_id


@pytest.mark.asyncio
async def test_get_next_question():
    """Get the next question in a session (real AI generation)."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        plan_id = await _create_plan(client, "React")

        resp = await client.post("/api/v1/sessions", json={"plan_id": plan_id})
        session_id = resp.json()["id"]

        resp = await client.get(f"/api/v1/sessions/{session_id}/next-question-poll")
        assert resp.status_code == 200
        data = resp.json()
        assert "question_id" in data
        assert "kp_id" in data
        assert data["type"] in ("choice_single", "true_false", "choice_multi", "fill_blank", "short_answer")
        assert "stem" in data["content"]


@pytest.mark.asyncio
async def test_submit_choice_answer():
    """Submit a choice answer and verify grading."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        plan_id = await _create_plan(client, "Vue.js")

        resp = await client.post("/api/v1/sessions", json={"plan_id": plan_id})
        session_id = resp.json()["id"]

        resp = await client.get(f"/api/v1/sessions/{session_id}/next-question-poll")
        question = resp.json()
        question_id = question["question_id"]

        # Submit an answer (pick first option or a guess)
        answer = "A"
        resp = await client.post(
            f"/api/v1/sessions/{session_id}/answer",
            json={"question_id": question_id, "user_answer": answer},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["response_id"]
        assert data["final_verdict"] in ("ai_correct", "ai_incorrect")
        assert "standard_answer" in data


@pytest.mark.asyncio
async def test_give_up():
    """Test give-up flow: score should be 0, standard answer revealed."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        plan_id = await _create_plan(client, "CSS")

        resp = await client.post("/api/v1/sessions", json={"plan_id": plan_id})
        session_id = resp.json()["id"]

        resp = await client.get(f"/api/v1/sessions/{session_id}/next-question-poll")
        question_id = resp.json()["question_id"]

        resp = await client.post(
            f"/api/v1/sessions/{session_id}/answer",
            json={"question_id": question_id, "user_answer": "", "is_give_up": True},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["final_verdict"] == "gave_up"
        assert data["is_correct"] is False
        assert data["standard_answer"]


@pytest.mark.asyncio
async def test_session_lifecycle():
    """Test complete session flow (pause/resume endpoints were removed)."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        plan_id = await _create_plan(client, "HTML")

        resp = await client.post("/api/v1/sessions", json={"plan_id": plan_id})
        session_id = resp.json()["id"]

        # Complete
        resp = await client.post(f"/api/v1/sessions/{session_id}/complete")
        assert resp.status_code == 200
        assert resp.json()["status"] == "completed"

        # Second completion is rejected
        resp = await client.post(f"/api/v1/sessions/{session_id}/complete")
        assert resp.status_code == 409


@pytest.mark.asyncio
async def test_session_summary():
    """Complete a session and get the summary."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        plan_id = await _create_plan(client, "SQL")

        resp = await client.post("/api/v1/sessions", json={"plan_id": plan_id})
        session_id = resp.json()["id"]

        # Complete without answering (summary should show 0)
        await client.post(f"/api/v1/sessions/{session_id}/complete")

        resp = await client.get(f"/api/v1/sessions/{session_id}/summary")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total_answered"] == 0
        assert data["correct_count"] == 0


@pytest.mark.asyncio
async def test_duplicate_session_returns_existing():
    """Creating a second session for the same plan returns the existing one."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        plan_id = await _create_plan(client, "GraphQL")

        resp1 = await client.post("/api/v1/sessions", json={"plan_id": plan_id})
        assert resp1.status_code == 200
        session_id_1 = resp1.json()["id"]

        resp2 = await client.post("/api/v1/sessions", json={"plan_id": plan_id})
        assert resp2.status_code == 200
        assert resp2.json()["id"] == session_id_1


@pytest.mark.asyncio
async def test_next_question_poll_pending_returns_context(monkeypatch):
    from unittest.mock import AsyncMock

    monkeypatch.setattr("app.services.question_delivery.generation_running", AsyncMock(return_value=True))
    """pending 轮询响应携带 KP 标题与进度上下文 (供前端加载骨架屏)。

    无 AI 调用: pending 分支在生成之前返回; ORM 直接播种预生成状态。
    """
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await _ensure_auth(client)
        async with async_session_factory() as db:
            alice = (await db.execute(select(User).where(User.username == "alice"))).scalar_one()
            outline_id = uuid4()
            kp_id = uuid4()
            db.add(
                Outline(
                    id=outline_id,
                    user_id=alice.id,
                    domain="PollPending",
                    status="active",
                    is_locked=True,
                )
            )
            await db.flush()
            db.add(
                KnowledgePoint(
                    id=kp_id,
                    outline_id=outline_id,
                    chapter_index=0,
                    title="轮询上下文知识点",
                    description="pending 分支播种知识点",
                    order_index=0,
                )
            )
            plan = Plan(id=uuid4(), outline_id=outline_id, user_id=alice.id, daily_minutes=30)
            db.add(plan)
            await db.flush()
            session = Session(
                id=uuid4(),
                plan_id=plan.id,
                user_id=alice.id,
                kp_queue=[str(kp_id), str(uuid4())],
                status="in_progress",
                current_index=0,
                pre_generation_status="pending",
                pre_generation_target_index=0,
                pre_generation_target_kp_id=kp_id,
                pre_generation_started_at=clock_now(),
            )
            db.add(session)
            await db.commit()
            session_id = session.id

        resp = await client.get(f"/api/v1/sessions/{session_id}/next-question-poll")
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["status"] == "pending"
        assert data["kp_id"] == str(kp_id)
        assert data["kp_title"] == "轮询上下文知识点"
        assert data["question_index"] == 1
        assert data["total_questions"] == 2
