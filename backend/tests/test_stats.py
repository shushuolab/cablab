"""Tests for Stats and History API endpoints."""

from uuid import uuid4

import pytest
import pytest_asyncio
from app.core.database import async_session_factory, engine
from app.main import app
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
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


async def _seed_active_outline(domain: str = "Python") -> str:
    """ORM 直接播种一条 active+locked 大纲及知识点, 返回 outline_id。

    旧 wizard 创建流程(create/generate/confirm + 真实 AI 等待)已删除。
    """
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
                    description=f"{domain} 播种知识点, 供统计测试",
                    order_index=i,
                    question_context={"core_concepts": [f"概念 {i + 1}"], "key_terms": [], "common_misconceptions": []},
                )
            )
        await db.commit()
    return str(outline_id)


async def _setup_plan_and_answer(client: AsyncClient, domain: str = "Python") -> dict:
    """Seed outline + plan + answer one question. Returns setup data."""
    await _ensure_auth(client)
    outline_id = await _seed_active_outline(domain)

    resp = await client.post(
        "/api/v1/plans/generate",
        json={"request_id": str(uuid4()), "outline_id": outline_id, "daily_minutes": 30},
    )
    plan_id = resp.json()["plan"]["id"]

    resp = await client.post("/api/v1/sessions", json={"plan_id": plan_id})
    session_id = resp.json()["id"]

    resp = await client.get(f"/api/v1/sessions/{session_id}/next-question-poll")
    question_id = resp.json()["question_id"]

    resp = await client.post(
        f"/api/v1/sessions/{session_id}/answer",
        json={"question_id": question_id, "user_answer": "A"},
    )
    return {
        "outline_id": outline_id,
        "plan_id": plan_id,
        "session_id": session_id,
        "question_id": question_id,
        "response_id": resp.json()["response_id"],
    }


@pytest_asyncio.fixture(autouse=True)
async def _dispose_pool():
    yield
    await engine.dispose()


@pytest.mark.asyncio
async def test_dashboard_stats():
    """Dashboard stats returns expected structure after answering."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await _setup_plan_and_answer(client, "Rust")

        resp = await client.get("/api/v1/stats/dashboard")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total_answers"] >= 1
        assert data["today_completed_count"] >= 1
        assert "streak" in data
        assert "overall_mastery" in data


@pytest.mark.asyncio
async def test_progress_stats():
    """Progress stats returns mastery distribution."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await _setup_plan_and_answer(client, "Swift")

        resp = await client.get("/api/v1/stats/progress")
        assert resp.status_code == 200
        data = resp.json()
        dist = data["mastery_distribution"]
        total_kps = dist["mastered"] + dist["partial"] + dist["unknown"]
        assert total_kps >= 1
        assert len(data["daily_study"]) > 0


@pytest.mark.asyncio
async def test_list_history():
    """History listing returns results after answering."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await _setup_plan_and_answer(client, "Go")

        resp = await client.get("/api/v1/history")
        assert resp.status_code == 200
        assert resp.json()["total"] >= 1


@pytest.mark.asyncio
async def test_history_detail():
    """Get detail for a specific history response."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        setup = await _setup_plan_and_answer(client, "Kotlin")

        resp = await client.get(f"/api/v1/history/{setup['response_id']}")
        assert resp.status_code == 200
        assert resp.json()["response_id"] == setup["response_id"]


@pytest.mark.asyncio
async def test_bookmark_and_remove():
    """Bookmark toggle."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        setup = await _setup_plan_and_answer(client, "Dart")
        qid = setup["question_id"]

        # Bookmark
        resp = await client.post(f"/api/v1/history/{qid}/bookmark")
        assert resp.status_code == 200
        assert resp.json()["is_bookmarked"] is True

        resp = await client.post(f"/api/v1/history/{qid}/bookmark")
        assert resp.json()["is_bookmarked"] is False
