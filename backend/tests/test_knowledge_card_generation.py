"""知识卡片生成链路 DB/API 测试 (懒生成状态机 / 无限退避重试 / 恢复重派发 / 归属 / 级联)。

Agent 调用 (knowledge_card._run_card_agent) monkeypatch 成确定性桩; 状态机与路由
走真实代码路径, 轮询 bundle 等终态; 退避间隔桩 _backoff_delay 归零加速。
临时用户 uuid 后缀 + teardown 级联清理 (account_service.delete_account)。
"""

import asyncio
import uuid

import pytest
import pytest_asyncio
from app.core.database import async_session_factory, engine
from app.core.security import get_password_hash
from app.main import app
from app.models.knowledge_card import KpKnowledgeCard
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.user import User
from app.schemas.ai_response import CardSectionAI, KnowledgeCardAIResponse
from app.services import knowledge_card
from app.services.ai_call import AIResponseError
from app.services.outline_service import delete_outline
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

TEMP_PASSWORD = "tmp_pass_123"

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture(autouse=True)
async def _dispose_pool():
    yield
    await engine.dispose()


@pytest_asyncio.fixture(autouse=True)
async def _clean_card_tasks():
    yield
    tasks = [t for s in list(knowledge_card._card_tasks.values()) for t in s]
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    knowledge_card._card_tasks.clear()


def _suffix() -> str:
    return uuid.uuid4().hex[:12]


@pytest_asyncio.fixture
async def temp_user_id():
    username = f"tmp_kc_{_suffix()}"
    async with async_session_factory() as db:
        user = User(username=username, password_hash=get_password_hash(TEMP_PASSWORD), nickname=username)
        db.add(user)
        await db.commit()
        await db.refresh(user)
        uid = user.id
    yield uid
    from app.services.account_service import delete_account

    async with async_session_factory() as db:
        row = (await db.execute(select(User).where(User.id == uid))).scalar_one_or_none()
        if row is not None:
            await delete_account(db, row)
            await db.commit()


@pytest_asyncio.fixture
async def kp_id(temp_user_id):
    async with async_session_factory() as db:
        outline = Outline(
            id=uuid.uuid4(),
            user_id=temp_user_id,
            domain=f"kc{_suffix()}",
            depth_type="basic",
            chapters_json=[{"title": "第一章", "description": "", "children": []}],
            status="active",
            is_locked=True,
        )
        db.add(outline)
        await db.flush()
        kp = KnowledgePoint(
            id=uuid.uuid4(),
            outline_id=outline.id,
            chapter_index=0,
            title=f"测试知识点{_suffix()}",
            description="用于知识卡生成链路测试",
            order_index=0,
            mastery_tag="unknown",
        )
        db.add(kp)
        await db.commit()
        await db.refresh(kp)
        return kp.id


@pytest_asyncio.fixture
async def client(temp_user_id):
    async with async_session_factory() as db:
        username = (await db.execute(select(User.username).where(User.id == temp_user_id))).scalar_one()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        resp = await c.post("/api/v1/auth/login", json={"username": username, "password": TEMP_PASSWORD})
        assert resp.status_code == 200, resp.text
        c.headers["Authorization"] = f"Bearer {resp.json()['access_token']}"
        yield c


@pytest_asyncio.fixture
async def other_client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        resp = await c.post("/api/v1/auth/login", json={"username": "bob", "password": "123456"})
        assert resp.status_code == 200
        c.headers["Authorization"] = f"Bearer {resp.json()['access_token']}"
        yield c


def _ok_response() -> KnowledgeCardAIResponse:
    return KnowledgeCardAIResponse(
        one_liner="测试一句话定义",
        key_terms=["术语一"],
        sections=[
            CardSectionAI(heading="是什么", body_markdown="正文一"),
            CardSectionAI(heading="为什么重要", body_markdown="正文二"),
            CardSectionAI(heading="核心思路", body_markdown="正文三"),
        ],
    )


def _stub_generation(monkeypatch, outcome=None):
    """桩 _run_card_agent; outcome=None 返回合法卡片, 异常实例则抛出。"""
    calls: list[dict] = []

    async def fake(db, user_id, prompt, *, curated_urls, kp_id=None):
        calls.append({"prompt": prompt, "curated_urls": curated_urls})
        if isinstance(outcome, Exception):
            raise outcome
        return outcome or _ok_response()

    monkeypatch.setattr(knowledge_card, "_run_card_agent", fake)
    return calls


def _stub_generation_sequence(monkeypatch, outcomes: list):
    """桩 _run_card_agent 按序列抛出/返回; 序列耗尽后返回合法卡片。退避归零。"""
    calls: list[dict] = []
    queue = list(outcomes)

    async def fake(db, user_id, prompt, *, curated_urls, kp_id=None):
        calls.append({"prompt": prompt, "curated_urls": curated_urls})
        outcome = queue.pop(0) if queue else None
        if isinstance(outcome, Exception):
            raise outcome
        return outcome or _ok_response()

    monkeypatch.setattr(knowledge_card, "_run_card_agent", fake)
    monkeypatch.setattr(knowledge_card, "_backoff_delay", lambda failures: 0)
    return calls


async def _wait_bundle(client, kp_id, want: set[str], timeout: float = 10.0) -> dict:
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        resp = await client.get(f"/api/v1/knowledge-cards/{kp_id}")
        assert resp.status_code == 200, resp.text
        bundle = resp.json()
        if bundle["status"] in want:
            return bundle
        await asyncio.sleep(0.2)
    raise AssertionError(f"知识卡状态未到达 {want}: {bundle}")


# --- 懒生成状态机 ---


async def test_not_generated_then_generate_to_ready(client, kp_id, monkeypatch):
    resp = await client.get(f"/api/v1/knowledge-cards/{kp_id}")
    assert resp.status_code == 200
    assert resp.json()["status"] == "not_generated"
    assert resp.json()["card"] is None

    calls = _stub_generation(monkeypatch)
    resp = await client.post(f"/api/v1/knowledge-cards/{kp_id}/generate")
    assert resp.status_code == 200
    assert resp.json()["status"] in {"pending", "generating"}

    bundle = await _wait_bundle(client, kp_id, {"ready"})
    assert bundle["card"]["version"] == 1
    assert bundle["card"]["one_liner"] == "测试一句话定义"
    assert len(bundle["card"]["sections"]) == 3
    assert bundle["generated_at"] is not None
    assert calls and "测试知识点" in calls[0]["prompt"]
    assert calls[0]["curated_urls"] == set()


async def test_generate_again_when_ready_409(client, kp_id, monkeypatch):
    _stub_generation(monkeypatch)
    await client.post(f"/api/v1/knowledge-cards/{kp_id}/generate")
    await _wait_bundle(client, kp_id, {"ready"})
    resp = await client.post(f"/api/v1/knowledge-cards/{kp_id}/generate")
    assert resp.status_code == 409


async def test_failure_auto_retries_to_ready(client, kp_id, monkeypatch):
    """前两次失败 → 无限退避重试自动到 ready, 无需用户点重试。"""
    calls = _stub_generation_sequence(monkeypatch, [AIResponseError("schema 不合规"), AIResponseError("二次失败")])
    await client.post(f"/api/v1/knowledge-cards/{kp_id}/generate")

    bundle = await _wait_bundle(client, kp_id, {"ready"})
    assert bundle["error_message"] is None
    assert len(calls) == 3
    async with async_session_factory() as db:
        row = (await db.execute(select(KpKnowledgeCard).where(KpKnowledgeCard.kp_id == kp_id))).scalar_one()
        assert row.attempts == 2  # 两次失败各记一笔, 成功不记


async def test_persistent_failure_stays_pending_and_retries(client, kp_id, monkeypatch):
    """持续失败: 无 failed 终态 — status 保持 pending/generating, attempts 递增, error_message 记录;
    故障恢复 (闸门放行) 后自动到 ready, 无需用户介入。"""
    gate = asyncio.Event()
    state = {"n": 0}

    async def flaky(db, user_id, prompt, *, curated_urls, kp_id=None):
        state["n"] += 1
        if not gate.is_set():
            raise AIResponseError("持续失败")
        return _ok_response()

    monkeypatch.setattr(knowledge_card, "_run_card_agent", flaky)
    monkeypatch.setattr(knowledge_card, "_backoff_delay", lambda failures: 0.05)
    await client.post(f"/api/v1/knowledge-cards/{kp_id}/generate")

    # 闸门关闭期间持续失败: 等到至少 2 次失败记账 (此时绝不可能 ready)
    deadline = asyncio.get_event_loop().time() + 10.0
    while asyncio.get_event_loop().time() < deadline:
        async with async_session_factory() as db:
            row = (await db.execute(select(KpKnowledgeCard).where(KpKnowledgeCard.kp_id == kp_id))).scalar_one()
            if row.attempts >= 2:
                break
        await asyncio.sleep(0.05)
    async with async_session_factory() as db:
        row = (await db.execute(select(KpKnowledgeCard).where(KpKnowledgeCard.kp_id == kp_id))).scalar_one()
        assert row.attempts >= 2
        assert row.status in ("pending", "generating")  # 永不 failed
        assert "重试" in (row.error_message or "")

    gate.set()  # 故障恢复 → 自动成功
    bundle = await _wait_bundle(client, kp_id, {"ready"})
    assert bundle["error_message"] is None


async def test_worker_exits_when_row_deleted(client, kp_id, temp_user_id, monkeypatch):
    """退避重试进行中删除目标 → 行级联删除, worker 下轮自检静默退出 (不再调用 AI)。"""
    calls = _stub_generation_sequence(monkeypatch, [AIResponseError("永远失败")] * 100)
    await client.post(f"/api/v1/knowledge-cards/{kp_id}/generate")
    # 等第一次失败发生
    deadline = asyncio.get_event_loop().time() + 10.0
    while not calls and asyncio.get_event_loop().time() < deadline:
        await asyncio.sleep(0.05)
    assert calls

    async with async_session_factory() as db:
        kp = (await db.execute(select(KnowledgePoint).where(KnowledgePoint.id == kp_id))).scalar_one()
        await delete_outline(db, kp.outline_id, temp_user_id)
        await db.commit()

    # worker 下轮自检发现行不存在 → 退出 (任务注册表清空, 调用停止增长)
    deadline = asyncio.get_event_loop().time() + 10.0
    while knowledge_card.has_live_card_task(kp_id) and asyncio.get_event_loop().time() < deadline:
        await asyncio.sleep(0.1)
    assert not knowledge_card.has_live_card_task(kp_id)
    settled = len(calls)
    await asyncio.sleep(0.3)
    assert len(calls) == settled


async def test_attempt_timeout_auto_retries(client, kp_id, monkeypatch):
    """单次尝试墙钟超时 → 记账退避 → 自动重试到 ready (asyncio.timeout 按次计)。"""
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "knowledge_card_process_timeout_seconds", 1)
    state = {"n": 0}

    async def slow_then_ok(db, user_id, prompt, *, curated_urls, kp_id=None):
        state["n"] += 1
        if state["n"] == 1:
            await asyncio.sleep(5)  # 超过 1s 墙钟 → TimeoutError
        return _ok_response()

    monkeypatch.setattr(knowledge_card, "_run_card_agent", slow_then_ok)
    monkeypatch.setattr(knowledge_card, "_backoff_delay", lambda failures: 0)
    await client.post(f"/api/v1/knowledge-cards/{kp_id}/generate")

    bundle = await _wait_bundle(client, kp_id, {"ready"}, timeout=15.0)
    assert bundle["error_message"] is None
    assert state["n"] == 2
    async with async_session_factory() as db:
        row = (await db.execute(select(KpKnowledgeCard).where(KpKnowledgeCard.kp_id == kp_id))).scalar_one()
        assert row.attempts == 1


async def test_recover_paid_card_restores_artifact_without_new_generation(client, kp_id, monkeypatch):
    calls = _stub_generation(monkeypatch)
    await client.post(f"/api/v1/knowledge-cards/{kp_id}/generate")
    await _wait_bundle(client, kp_id, {"ready"})
    # 手工拨回 generating 且无在途任务 → 下次 GET 重置 pending 并重派发 (不再标 failed)
    async with async_session_factory() as db:
        row = (await db.execute(select(KpKnowledgeCard).where(KpKnowledgeCard.kp_id == kp_id))).scalar_one()
        row.status = "generating"
        await db.commit()
    bundle = await _wait_bundle(client, kp_id, {"ready"})
    assert bundle["error_message"] is None
    assert len(calls) == 1  # 已完成的内容直接恢复，不产生新的供应商调用。


# --- 归属 ---


async def test_cross_user_403_and_missing_404(other_client, kp_id):
    resp = await other_client.get(f"/api/v1/knowledge-cards/{kp_id}")
    assert resp.status_code == 403
    resp = await other_client.get(f"/api/v1/knowledge-cards/{uuid.uuid4()}")
    assert resp.status_code == 404
    resp = await other_client.post(f"/api/v1/knowledge-cards/{kp_id}/generate")
    assert resp.status_code == 403


# --- 级联 ---


async def test_delete_outline_cascades_card(client, kp_id, temp_user_id, monkeypatch):
    _stub_generation(monkeypatch)
    await client.post(f"/api/v1/knowledge-cards/{kp_id}/generate")
    await _wait_bundle(client, kp_id, {"ready"})
    async with async_session_factory() as db:
        kp = (await db.execute(select(KnowledgePoint).where(KnowledgePoint.id == kp_id))).scalar_one()
        await delete_outline(db, kp.outline_id, temp_user_id)
        await db.commit()
        row = (await db.execute(select(KpKnowledgeCard).where(KpKnowledgeCard.kp_id == kp_id))).scalar_one_or_none()
        assert row is None


async def test_generation_activity_is_separate_from_chat_and_clears_at_ready(client, kp_id, monkeypatch):
    from app.services.agent_activity import clear_activity, make_activity_key, mark_tool_start

    gate = asyncio.Event()
    started = asyncio.Event()
    generation_key = make_activity_key("card_generation", kp_id)
    chat_key = make_activity_key("card_chat", kp_id)

    async def fake(db, user_id, prompt, *, curated_urls, kp_id=None):
        mark_tool_start(generation_key, "web_search")
        started.set()
        await gate.wait()
        return _ok_response()

    monkeypatch.setattr(knowledge_card, "_run_card_agent", fake)
    await client.post(f"/api/v1/knowledge-cards/{kp_id}/generate")
    await asyncio.wait_for(started.wait(), timeout=5)
    mark_tool_start(chat_key, "web_fetch")
    try:
        response = await client.get(f"/api/v1/knowledge-cards/{kp_id}")
        assert response.json()["generation_activity"] == "web_search"
        chat = await client.get(f"/api/v1/knowledge-cards/{kp_id}/agent-activity")
        assert chat.json()["activity"] == "web_fetch"
        gate.set()
        ready = await _wait_bundle(client, kp_id, {"ready"})
        assert ready["generation_activity"] is None
    finally:
        gate.set()
        clear_activity(chat_key)
        clear_activity(generation_key)
