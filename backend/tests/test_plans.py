"""Tests for the Plan API endpoints (大纲经 ORM 直接播种, 无 AI 依赖)."""

from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from app.core.clock import today
from app.core.database import async_session_factory, engine
from app.main import app
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.user import User
from app.schemas.ai_response import PlanGenerationResponse
from app.services import outline_service, plan_service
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


async def _create_confirmed_outline(domain: str = "JVM") -> str:
    """ORM 直接播种一条 active+locked 大纲及知识点, 返回 outline_id。

    旧 wizard 创建流程(create/generate/confirm + 真实 AI 等待)已删除;
    计划生成只要求大纲存在且有知识点。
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
                    description=f"{domain} 播种知识点, 供计划生成测试",
                    order_index=i,
                    question_context={"core_concepts": [f"概念 {i + 1}"], "key_terms": [], "common_misconceptions": []},
                )
            )
        await db.commit()
    return str(outline_id)


@pytest_asyncio.fixture(autouse=True)
async def _dispose_pool():
    yield
    await engine.dispose()


@pytest_asyncio.fixture
async def auth_client():
    """登录测试用户并返回带认证头的 HTTP 客户端。"""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/auth/login",
            json={"username": "alice", "password": "123456"},
        )
        assert resp.status_code == 200
        token = resp.json()["access_token"]
        client.headers["Authorization"] = f"Bearer {token}"
        yield client


@pytest.mark.asyncio
async def test_plan_generation_injects_enriched_depth_context(monkeypatch):
    """计划 prompt 注入所选档位的富化文本(label+description+duration), 而非裸 slug。"""
    outline_id = await _create_confirmed_outline("FP&A")
    async with async_session_factory() as db:
        outline = (await db.execute(select(Outline).where(Outline.id == UUID(outline_id)))).scalar_one()
        outline.depth_type = "exam_sprint"
        outline.depth_options_json = [
            {
                "depth_type": "exam_sprint",
                "label": "考点速通",
                "description": "只背高频考点",
                "estimated_duration": "2-3 周",
            },
        ]
        await db.commit()

    prompts: list[str] = []

    async def fake_ai_json(**kwargs):
        prompts.append(kwargs["messages"][0]["content"])
        return PlanGenerationResponse(
            estimated_cycle_days=30,
            estimated_completion_date=today().isoformat(),
            total_daily_questions=10,
            explanation="x",
        )

    monkeypatch.setattr(plan_service, "resolve_and_call_ai_json", fake_ai_json)

    async with async_session_factory() as db:
        alice = (await db.execute(select(User).where(User.username == "alice"))).scalar_one()
        await plan_service.generate_plan(db, alice.id, UUID(outline_id), 30, request_id=uuid4())
        await db.commit()

    assert len(prompts) == 1
    assert "「考点速通」(exam_sprint): 只背高频考点, 预计学习时长 2-3 周" in prompts[0]


@pytest.mark.asyncio
async def test_generate_plan(auth_client: AsyncClient):
    """Generate a plan for a confirmed outline and verify the response."""
    client = auth_client
    outline_id = await _create_confirmed_outline("Python")

    resp = await client.post(
        "/api/v1/plans/generate",
        json={"request_id": str(uuid4()), "outline_id": outline_id, "daily_minutes": 30},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert "plan" in data
    plan = data["plan"]
    assert plan["outline_id"] == outline_id
    assert plan["daily_minutes"] == 30
    assert plan["total_questions"] >= 1
    assert plan["status"] == "active"
    assert plan["new_review_ratio"]
    assert plan["question_strategy"]

    # Can retrieve via GET
    plan_id = plan["id"]
    resp = await client.get(f"/api/v1/plans/{plan_id}")
    assert resp.status_code == 200
    assert resp.json()["id"] == plan_id

    # Can retrieve by outline
    resp = await client.get(f"/api/v1/plans/outline/{outline_id}")
    assert resp.status_code == 200
    assert resp.json()["id"] == plan_id


@pytest.mark.asyncio
async def test_list_plans(auth_client: AsyncClient):
    client = auth_client
    resp = await client.get("/api/v1/plans")
    assert resp.status_code == 200
    assert isinstance(resp.json(), list)


@pytest.mark.asyncio
async def test_update_plan(auth_client: AsyncClient):
    client = auth_client
    outline_id = await _create_confirmed_outline("Rust")

    resp = await client.post(
        "/api/v1/plans/generate",
        json={"request_id": str(uuid4()), "outline_id": outline_id, "daily_minutes": 45},
    )
    plan_id = resp.json()["plan"]["id"]

    resp = await client.put(
        f"/api/v1/plans/{plan_id}",
        json={"total_questions": 5},
    )
    assert resp.status_code == 200
    assert resp.json()["total_questions"] == 5


@pytest.mark.asyncio
async def test_duplicate_plan_rejected(auth_client: AsyncClient):
    client = auth_client
    outline_id = await _create_confirmed_outline("Go")

    await client.post(
        "/api/v1/plans/generate",
        json={"request_id": str(uuid4()), "outline_id": outline_id, "daily_minutes": 30},
    )

    resp = await client.post(
        "/api/v1/plans/generate",
        json={"request_id": str(uuid4()), "outline_id": outline_id, "daily_minutes": 30},
    )
    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_daily_queue(auth_client: AsyncClient):
    """Test the daily queue preview endpoint."""
    client = auth_client
    outline_id = await _create_confirmed_outline("Scala")

    resp = await client.post(
        "/api/v1/plans/generate",
        json={"request_id": str(uuid4()), "outline_id": outline_id, "daily_minutes": 30},
    )
    plan_id = resp.json()["plan"]["id"]

    resp = await client.get(f"/api/v1/plans/{plan_id}/daily-queue")
    assert resp.status_code == 200
    data = resp.json()
    assert "queue" in data
    assert "total" in data
    assert isinstance(data["queue"], list)


@pytest.mark.asyncio
async def test_reduce_no_active_session(auth_client: AsyncClient):
    """Test reduce fails when no active session exists."""
    client = auth_client
    outline_id = await _create_confirmed_outline("Elixir")

    resp = await client.post(
        "/api/v1/plans/generate",
        json={"request_id": str(uuid4()), "outline_id": outline_id, "daily_minutes": 30},
    )
    plan_id = resp.json()["plan"]["id"]

    resp = await client.post(
        f"/api/v1/plans/{plan_id}/reduce",
        json={"reduce_by": 3},
    )
    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_update_plan_auto_adjust(auth_client: AsyncClient):
    """Test toggling auto_adjust_enabled on a plan."""
    client = auth_client
    outline_id = await _create_confirmed_outline("Swift")

    resp = await client.post(
        "/api/v1/plans/generate",
        json={"request_id": str(uuid4()), "outline_id": outline_id, "daily_minutes": 30},
    )
    plan_id = resp.json()["plan"]["id"]

    # Default is true, set to false
    resp = await client.put(
        f"/api/v1/plans/{plan_id}",
        json={"auto_adjust_enabled": False},
    )
    assert resp.status_code == 200
    assert resp.json()["auto_adjust_enabled"] is False

    # Set back to true
    resp = await client.put(
        f"/api/v1/plans/{plan_id}",
        json={"auto_adjust_enabled": True},
    )
    assert resp.status_code == 200
    assert resp.json()["auto_adjust_enabled"] is True
