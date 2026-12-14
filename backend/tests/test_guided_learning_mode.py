"""创建前学习顺序直存 API: 临时用户隔离, 真实数据库, 不调用付费模型。"""

from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from app.core.clock import today
from app.core.database import async_session_factory, engine
from app.core.security import get_password_hash
from app.main import app
from app.models.guided_outline import GuidedOutlineDraft, GuidedOutlineMessage
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.user import User
from app.schemas.ai_response import PlanGenerationResponse
from app.services import guided_outline_service, outline_service
from app.services.account_service import delete_account
from app.services.guided_outline_common import append_message, turn_lock_name
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update

pytestmark = pytest.mark.asyncio

_PASSWORD = "tmp_guided_mode_123"


@pytest_asyncio.fixture
async def env(monkeypatch):
    """仅创建/清理本测试自己的用户, 最后释放连接池。"""
    ai_mocks = {
        "agent": AsyncMock(side_effect=AssertionError("学习顺序直存不得执行对话 Agent")),
        "memo": AsyncMock(side_effect=AssertionError("学习顺序直存不得执行备注检查点")),
        "plan": AsyncMock(side_effect=AssertionError("学习顺序直存不得生成计划")),
    }
    monkeypatch.setattr("app.api.v1.guided_outlines.run_agent_turn", ai_mocks["agent"])
    monkeypatch.setattr("app.services.guided_outline_agent.run_memo_round", ai_mocks["memo"])
    monkeypatch.setattr("app.services.plan_service._call_ai_generate_plan", ai_mocks["plan"])
    user_ids = []
    try:
        async with async_session_factory() as db:
            users = []
            password_hash = get_password_hash(_PASSWORD)
            for role in ("owner", "other"):
                username = f"tmp_glm_{role}_{uuid4().hex[:12]}"
                user = User(username=username, nickname=username, password_hash=password_hash)
                db.add(user)
                await db.flush()
                await db.refresh(user)
                user_ids.append(user.id)
                users.append({"id": user.id, "username": username})
            draft = GuidedOutlineDraft(
                user_id=users[0]["id"],
                status="active",
                domain="学习顺序隔离测试",
                depth_type="fundamental",
                recommended_depth="fundamental",
                depth_options_json=[
                    {
                        "depth_type": "fundamental",
                        "label": "基础入门",
                        "description": "从基础概念开始",
                        "estimated_duration": "一周",
                    }
                ],
                depth_options_status="ready",
                chapters_json=[
                    {
                        "title": "基础章节",
                        "description": "保持完整章节与知识点内容",
                        "kp_status": "completed",
                        "kp_error": None,
                        "knowledge_points": [
                            {
                                "id": str(uuid4()),
                                "title": "基础知识点",
                                "description": "概念与应用",
                                "order_index": 0,
                                "question_context": {"core_concepts": ["概念", "应用"]},
                                "user_note": "保留知识点要求",
                                "references": [{"url": "https://example.com/reference", "note": "核对概念"}],
                            }
                        ],
                    }
                ],
                generation_status="completed",
                revision=3,
                daily_minutes=20,
                initial_question_count=2,
                preferences_json={
                    "style_tags": ["多举例子"],
                    "style_note": "说明实际用途",
                    "general_notes": ["零基础"],
                },
                preferences_acknowledged=False,
                ai_notes_json=["保留用户背景"],
            )
            db.add(draft)
            await db.flush()
            await db.refresh(draft)
            draft_id = draft.id
            await append_message(db, draft, "user", "请保留当前学习方案")
            await append_message(db, draft, "ai", "请确认学习方案。", meta={"card": "confirm"})
            await db.commit()
        yield {"owner": users[0], "other": users[1], "draft_id": draft_id, "ai": ai_mocks}
    finally:
        try:
            async with async_session_factory() as db:
                users = (await db.scalars(select(User).where(User.id.in_(user_ids)))).all()
                for user in users:
                    await delete_account(db, user)
                await db.commit()
        finally:
            await engine.dispose()


@pytest_asyncio.fixture
async def client(env):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/v1/auth/login", json={"username": env["owner"]["username"], "password": _PASSWORD}
        )
        assert response.status_code == 200, response.text
        client.headers["Authorization"] = f"Bearer {response.json()['access_token']}"
        yield client


async def _saved_state(draft_id: UUID) -> dict:
    """对比原始列与消息, 不以响应投影代替持久化断言。"""
    async with async_session_factory() as db:
        draft = (
            (await db.execute(select(GuidedOutlineDraft.__table__).where(GuidedOutlineDraft.id == draft_id)))
            .mappings()
            .one()
        )
        messages = (
            (
                await db.execute(
                    select(GuidedOutlineMessage.__table__)
                    .where(GuidedOutlineMessage.draft_id == draft_id)
                    .order_by(GuidedOutlineMessage.seq)
                )
            )
            .mappings()
            .all()
        )
        return {"draft": dict(draft), "messages": [dict(message) for message in messages]}


@pytest.mark.parametrize("learning_mode", ["question_first", "knowledge_first"])
async def test_save_learning_mode_roundtrip_without_other_changes(client, env, learning_mode):
    draft_id = env["draft_id"]
    initial_mode = "knowledge_first" if learning_mode == "question_first" else "question_first"
    async with async_session_factory() as db:
        await db.execute(
            update(GuidedOutlineDraft).where(GuidedOutlineDraft.id == draft_id).values(learning_mode=initial_mode)
        )
        await db.commit()
    path = f"/api/v1/outlines/guided/{draft_id}"
    initial = await client.get(path)
    assert initial.status_code == 200, initial.text
    before = await _saved_state(draft_id)

    response = await client.post(f"{path}/learning-mode", json={"learning_mode": learning_mode})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["draft"]["learning_mode"] == learning_mode
    assert body["messages"] == initial.json()["messages"]
    assert body["turn"] == initial.json()["turn"]
    for key, value in initial.json()["draft"].items():
        if key not in {"learning_mode", "updated_at"}:
            assert body["draft"][key] == value, key
    refreshed = await client.get(path)
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json() == body
    after = await _saved_state(draft_id)
    assert after["draft"]["learning_mode"] == learning_mode
    for key, value in before["draft"].items():
        if key not in {"learning_mode", "updated_at"}:
            assert after["draft"][key] == value, key
    assert after["messages"] == before["messages"]

    repeated = await client.post(f"{path}/learning-mode", json={"learning_mode": learning_mode})
    assert repeated.status_code == 200, repeated.text
    assert repeated.json() == body
    assert await _saved_state(draft_id) == after
    for ai_mock in env["ai"].values():
        ai_mock.assert_not_awaited()


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"learning_mode": "other"},
        {"learning_mode": "QUESTION_FIRST"},
        {"learning_mode": " knowledge_first "},
        {"learning_mode": ""},
        {"learning_mode": None},
        {"learning_mode": True},
        {"learning_mode": 1},
    ],
)
async def test_invalid_learning_mode_is_422_without_mutation(client, env, payload):
    before = await _saved_state(env["draft_id"])
    response = await client.post(f"/api/v1/outlines/guided/{env['draft_id']}/learning-mode", json=payload)
    assert response.status_code == 422, response.text
    assert await _saved_state(env["draft_id"]) == before


async def test_learning_mode_requires_authentication_and_ownership(client, env):
    path = f"/api/v1/outlines/guided/{env['draft_id']}/learning-mode"
    before = await _saved_state(env["draft_id"])
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as other:
        unauthenticated = await other.post(path, json={"learning_mode": "knowledge_first"})
        assert unauthenticated.status_code == 401, unauthenticated.text
        login = await other.post(
            "/api/v1/auth/login", json={"username": env["other"]["username"], "password": _PASSWORD}
        )
        assert login.status_code == 200, login.text
        other.headers["Authorization"] = f"Bearer {login.json()['access_token']}"
        forbidden = await other.post(path, json={"learning_mode": "knowledge_first"})
        assert forbidden.status_code == 403, forbidden.text
    missing = await client.post(
        f"/api/v1/outlines/guided/{uuid4()}/learning-mode", json={"learning_mode": "knowledge_first"}
    )
    assert missing.status_code == 404, missing.text
    assert await _saved_state(env["draft_id"]) == before


@pytest.mark.parametrize("status", ["committed", "abandoned"])
async def test_closed_draft_rejects_learning_mode(client, env, status):
    async with async_session_factory() as db:
        await db.execute(
            update(GuidedOutlineDraft).where(GuidedOutlineDraft.id == env["draft_id"]).values(status=status)
        )
        await db.commit()
    before = await _saved_state(env["draft_id"])
    response = await client.post(
        f"/api/v1/outlines/guided/{env['draft_id']}/learning-mode", json={"learning_mode": "knowledge_first"}
    )
    assert response.status_code == 409, response.text
    assert await _saved_state(env["draft_id"]) == before


@pytest.mark.parametrize("request_lock", [False, True])
async def test_busy_turn_rejects_learning_mode(client, env, request_lock):
    before = await _saved_state(env["draft_id"])
    lock_name = turn_lock_name(env["draft_id"])
    if request_lock:
        lock_name = f"request:{lock_name}"
    async with outline_service._get_loop_lock(lock_name):
        response = await client.post(
            f"/api/v1/outlines/guided/{env['draft_id']}/learning-mode", json={"learning_mode": "knowledge_first"}
        )
    assert response.status_code == 409, response.text
    assert await _saved_state(env["draft_id"]) == before


async def test_closed_between_precheck_and_locked_save_returns_409(client, env, monkeypatch):
    original_update = guided_outline_service.update_draft_locked

    async def close_before_update(draft_id, expected_revision, mutator):
        async with async_session_factory() as db:
            await db.execute(
                update(GuidedOutlineDraft).where(GuidedOutlineDraft.id == draft_id).values(status="abandoned")
            )
            await db.commit()
        return await original_update(draft_id, expected_revision, mutator)

    monkeypatch.setattr(guided_outline_service, "update_draft_locked", close_before_update)
    before = await _saved_state(env["draft_id"])
    response = await client.post(
        f"/api/v1/outlines/guided/{env['draft_id']}/learning-mode", json={"learning_mode": "knowledge_first"}
    )
    assert response.status_code == 409, response.text
    after = await _saved_state(env["draft_id"])
    assert after["draft"]["status"] == "abandoned"
    assert after["draft"]["learning_mode"] == before["draft"]["learning_mode"]
    assert after["messages"] == before["messages"]


@pytest.mark.parametrize("silent", [False, True])
async def test_existing_preferences_request_keeps_saved_learning_mode(client, env, silent):
    path = f"/api/v1/outlines/guided/{env['draft_id']}"
    saved = await client.post(f"{path}/learning-mode", json={"learning_mode": "knowledge_first"})
    assert saved.status_code == 200, saved.text
    prefs = {"style_tags": ["简明扼要"], "style_note": "先给例子", "general_notes": ["保持进度"]}
    response = await client.post(f"{path}/preferences", params={"silent": str(silent).lower()}, json=prefs)
    assert response.status_code == 200, response.text
    assert response.json()["draft"]["preferences"] == prefs
    assert response.json()["draft"]["learning_mode"] == "knowledge_first"
    state = await _saved_state(env["draft_id"])
    assert state["draft"]["learning_mode"] == "knowledge_first"
    for ai_mock in env["ai"].values():
        ai_mock.assert_not_awaited()


async def test_rest_saved_learning_mode_is_copied_on_commit(client, env):
    memo = env["ai"]["memo"]
    memo.side_effect = None
    plan_ai = env["ai"]["plan"]
    plan_ai.side_effect = None
    plan_ai.return_value = PlanGenerationResponse(
        total_daily_questions=2, estimated_completion_date=today().isoformat()
    )
    path = f"/api/v1/outlines/guided/{env['draft_id']}"
    saved = await client.post(f"{path}/learning-mode", json={"learning_mode": "knowledge_first"})
    assert saved.status_code == 200, saved.text
    memo.assert_not_awaited()
    plan_ai.assert_not_awaited()

    response = await client.post(f"{path}/commit")
    assert response.status_code == 200, response.text
    assert response.json()["outline"]["learning_mode"] == "knowledge_first"
    outline_id = UUID(response.json()["outline"]["id"])
    async with async_session_factory() as db:
        outline = await db.get(Outline, outline_id)
        assert outline.user_id == env["owner"]["id"]
        assert outline.learning_mode == "knowledge_first"
        draft = await db.get(GuidedOutlineDraft, env["draft_id"])
        assert draft.status == "committed"
        assert draft.learning_mode == "knowledge_first"
        assert draft.committed_outline_id == outline_id
        plan = await db.scalar(select(Plan).where(Plan.outline_id == outline_id))
        assert plan.daily_minutes == 20
        assert plan.initial_question_count == 2
    memo.assert_awaited_once_with(env["draft_id"], env["owner"]["id"])
    plan_ai.assert_awaited_once()
    env["ai"]["agent"].assert_not_awaited()
