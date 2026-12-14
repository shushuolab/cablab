"""AI 引导式创建 API 测试(生命周期 / 卡片动作 / 权限 / 重开; chat 冒烟走真实 AI)。

卡片动作测试把路由模块里的 run_agent_turn monkeypatch 成记录器, 保持确定性;
chat 冒烟测试走真实 AI(依赖已种子的 guided_outline_chat 函数点)。
"""

import asyncio
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from app.core.database import async_session_factory, engine
from app.main import app
from app.models.guided_outline import GuidedOutlineDraft, GuidedOutlineMessage
from app.models.user import User
from app.services import guided_outline_generation as gen
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select


@pytest_asyncio.fixture(autouse=True)
async def _dispose_pool():
    yield
    await engine.dispose()


@pytest_asyncio.fixture(autouse=True)
async def _clean_drafts():
    """清掉 alice/bob 的引导草稿, 避免"单 active 草稿"规则串扰。

    DB 清理只在 setup 做: teardown 里访问 DB 可能晚于 engine.dispose(),
    会把旧事件循环的连接还进新池, 污染下一个测试(cross-loop Future 错误)。
    teardown 只排空后台任务(set_title 会 kickoff 深度选项预生成), 与任务同 loop。
    """
    async with async_session_factory() as db:
        users = (await db.execute(select(User.id).where(User.username.in_(["alice", "bob"])))).scalars().all()
        if users:
            await db.execute(delete(GuidedOutlineDraft).where(GuidedOutlineDraft.user_id.in_(users)))
        await db.commit()
    yield
    tasks = [t for s in list(gen._guided_draft_tasks.values()) for t in s]
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    gen._guided_draft_tasks.clear()


@pytest_asyncio.fixture
async def auth_client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/api/v1/auth/login", json={"username": "alice", "password": "123456"})
        assert resp.status_code == 200
        client.headers["Authorization"] = f"Bearer {resp.json()['access_token']}"
        yield client


@pytest_asyncio.fixture
async def bob_client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/api/v1/auth/login", json={"username": "bob", "password": "123456"})
        assert resp.status_code == 200
        client.headers["Authorization"] = f"Bearer {resp.json()['access_token']}"
        yield client


def _stub_agent_turn(monkeypatch, events: list[str] | None = None) -> list[UUID]:
    """把路由模块的 run_agent_turn / run_memo_round 换成记录器(不触发真实 AI)。

    events 提供时按发生顺序记录 "memo" / "turn" (测检查点与生成/回应的先后)。
    """
    calls: list[UUID] = []

    async def fake_turn(draft_id: UUID, user_id: UUID) -> None:
        calls.append(draft_id)
        if events is not None:
            events.append("turn")

    async def fake_memo(draft_id: UUID, user_id: UUID) -> None:
        if events is not None:
            events.append("memo")

    monkeypatch.setattr("app.api.v1.guided_outlines.run_agent_turn", fake_turn)
    monkeypatch.setattr("app.services.guided_outline_agent.run_memo_round", fake_memo)
    return calls


_DEFAULT_DEPTH_OPTIONS = [
    {"depth_type": "fundamental", "label": "深入浅出", "description": "d", "estimated_duration": "2 周"},
    {"depth_type": "deep_dive", "label": "深度钻研", "description": "d", "estimated_duration": "6 周"},
]


async def _seed_full_draft(
    username: str = "alice",
    depth_type: str | None = "fundamental",
    depth_options: list | None = None,
) -> UUID:
    """ORM 直接种一条"大纲已生成完毕"的完整草稿, 返回 draft_id。"""
    kp1, kp2 = str(uuid4()), str(uuid4())
    async with async_session_factory() as db:
        user = (await db.execute(select(User).where(User.username == username))).scalar_one()
        draft = GuidedOutlineDraft(
            user_id=user.id,
            status="active",
            domain="测试围棋",
            depth_type=depth_type,
            depth_options_json=_DEFAULT_DEPTH_OPTIONS if depth_options is None else depth_options,
            depth_options_status="ready",
            chapters_json=[
                {
                    "title": "入门规则",
                    "description": "棋具与基本规则",
                    "kp_status": "completed",
                    "kp_error": None,
                    "knowledge_points": [
                        {
                            "id": kp1,
                            "title": "气与提子",
                            "description": "d",
                            "order_index": 0,
                            "question_context": {"core_concepts": ["气"], "key_terms": [], "common_misconceptions": []},
                            "user_note": None,
                        },
                        {
                            "id": kp2,
                            "title": "棋盘坐标",
                            "description": "d",
                            "order_index": 1,
                            "question_context": {},
                            "user_note": None,
                        },
                    ],
                }
            ],
            generation_status="completed",
            revision=1,
            daily_minutes=None,
            preferences_json=None,
            preferences_acknowledged=False,
        )
        db.add(draft)
        await db.commit()
        return draft.id


# ---------------------------------------------------------------------------
# 生命周期
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_start_creates_draft_with_intro(auth_client: AsyncClient):
    resp = await auth_client.post("/api/v1/outlines/guided/start")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["draft"]["status"] == "active"
    assert data["draft"]["stage"] == "topic"
    assert data["draft"]["domain"] is None
    assert len(data["messages"]) == 1
    assert data["messages"][0]["role"] == "ai"
    assert data["messages"][0]["seq"] == 1
    assert "学习规划助手" in data["messages"][0]["content"]


@pytest.mark.asyncio
async def test_start_resumes_same_draft(auth_client: AsyncClient):
    first = (await auth_client.post("/api/v1/outlines/guided/start")).json()
    second = (await auth_client.post("/api/v1/outlines/guided/start")).json()
    assert first["draft"]["id"] == second["draft"]["id"]
    # 续聊不重复追加开场白
    assert len(second["messages"]) == 1


@pytest.mark.asyncio
async def test_get_bundle_ownership(auth_client: AsyncClient, bob_client: AsyncClient):
    draft_id = (await auth_client.post("/api/v1/outlines/guided/start")).json()["draft"]["id"]
    resp = await bob_client.get(f"/api/v1/outlines/guided/{draft_id}")
    assert resp.status_code == 403
    resp = await auth_client.get(f"/api/v1/outlines/guided/{uuid4()}")
    assert resp.status_code == 404
    resp = await auth_client.get(f"/api/v1/outlines/guided/{draft_id}")
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_restart_abandons_old_draft(auth_client: AsyncClient):
    old_id = (await auth_client.post("/api/v1/outlines/guided/start")).json()["draft"]["id"]
    resp = await auth_client.post(f"/api/v1/outlines/guided/{old_id}/restart")
    assert resp.status_code == 200, resp.text
    new_id = resp.json()["draft"]["id"]
    assert new_id != old_id
    async with async_session_factory() as db:
        old = (await db.execute(select(GuidedOutlineDraft).where(GuidedOutlineDraft.id == UUID(old_id)))).scalar_one()
        assert old.status == "abandoned"


# ---------------------------------------------------------------------------
# 卡片动作(agent 回应用桩替代)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_minutes_choice(auth_client: AsyncClient, monkeypatch):
    calls = _stub_agent_turn(monkeypatch)
    draft_id = await _seed_full_draft()
    resp = await auth_client.post(f"/api/v1/outlines/guided/{draft_id}/minutes", json={"daily_minutes": 30})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["draft"]["daily_minutes"] == 30
    assert data["draft"]["stage"] == "confirm"
    user_msgs = [m for m in data["messages"] if m["role"] == "user"]
    assert user_msgs[-1]["content"] == "我选择：每天 30 分钟"
    assert calls == []  # 题量说明由服务端直接展示, 不额外调用模型重复解释。
    # 时长选择后先沟通首次题量, 不提前揭示最终确认卡。
    confirm_cards = [m for m in data["messages"] if (m.get("meta") or {}).get("card") == "confirm"]
    assert confirm_cards == []
    assert data["draft"]["initial_question_count"] is None
    assert data["messages"][-1]["meta"]["card"] == "question_count_pick"
    estimate = next(
        m["content"] for m in reversed(data["messages"]) if (m.get("meta") or {}).get("daily_minutes_changed")
    )
    assert "首次学习预计安排 4 题" in estimate
    assert "答题耗时和表现动态调整" in estimate


@pytest.mark.asyncio
async def test_confirm_card_backfill_idempotent(auth_client: AsyncClient, monkeypatch):
    """兜底幂等: 时长选择之后已有 confirm 锚点时不再补发(Agent 正常揭示不产生重复卡)。"""
    _stub_agent_turn(monkeypatch)
    draft_id = await _seed_full_draft()
    resp = await auth_client.post(f"/api/v1/outlines/guided/{draft_id}/minutes", json={"daily_minutes": 30})
    assert resp.status_code == 200, resp.text
    first_msgs = resp.json()["messages"]

    from app.services.guided_outline_service import ensure_confirm_card_revealed

    async with async_session_factory() as db:
        draft = await db.get(GuidedOutlineDraft, draft_id)
        draft.initial_question_count = 3
        await db.commit()
        assert await ensure_confirm_card_revealed(db, draft_id) is True
        await db.commit()
        first_msgs = (await auth_client.get(f"/api/v1/outlines/guided/{draft_id}")).json()["messages"]
        assert await ensure_confirm_card_revealed(db, draft_id) is False

    resp2 = await auth_client.get(f"/api/v1/outlines/guided/{draft_id}")
    assert len(resp2.json()["messages"]) == len(first_msgs)


@pytest.mark.asyncio
async def test_chat_backfills_missing_confirm_card(auth_client: AsyncClient, monkeypatch):
    """不变量自愈: 时长已选但无 confirm 锚点(Agent 漏调工具的线上事故现场),
    任意一轮对话结束后服务端补发确认卡。"""
    _stub_agent_turn(monkeypatch)
    draft_id = await _seed_full_draft()

    # ORM 直接构造事故现场: 四要素齐备 + 时长选择消息, 但没有 confirm 锚点
    from app.services.guided_outline_common import append_message

    async with async_session_factory() as db:
        draft = (await db.execute(select(GuidedOutlineDraft).where(GuidedOutlineDraft.id == draft_id))).scalar_one()
        draft.daily_minutes = 15
        draft.initial_question_count = 3
        await append_message(db, draft, "user", "我选择：每天 15 分钟")
        await db.commit()

    resp = await auth_client.post(f"/api/v1/outlines/guided/{draft_id}/chat", json={"message": "没有啊"})
    assert resp.status_code == 200, resp.text
    msgs = resp.json()["messages"]
    confirm_cards = [m for m in msgs if (m.get("meta") or {}).get("card") == "confirm"]
    assert len(confirm_cards) == 1
    assert confirm_cards[0]["role"] == "ai"
    # 卡片锚点在本轮用户消息之后(时间线底部)
    last_user_seq = max(m["seq"] for m in msgs if m["role"] == "user")
    assert confirm_cards[0]["seq"] > last_user_seq


@pytest.mark.asyncio
async def test_depth_choice_triggers_generation(auth_client: AsyncClient, monkeypatch):
    events: list[str] = []
    calls = _stub_agent_turn(monkeypatch, events)
    started: list[UUID] = []

    async def fake_start(draft_id: UUID, user_id: UUID) -> bool:
        started.append(draft_id)
        events.append("generation")
        return True

    monkeypatch.setattr("app.api.v1.guided_outlines.start_outline_generation", fake_start)
    draft_id = await _seed_full_draft()
    resp = await auth_client.post(f"/api/v1/outlines/guided/{draft_id}/depth", json={"depth_type": "deep_dive"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["draft"]["depth_type"] == "deep_dive"
    assert started == [draft_id]
    assert calls == []
    # 备注检查点必须在生成派发之前(生成 worker 在派发点读取 ai_notes)
    assert events == ["generation"]
    # 无效档位 → 400
    resp = await auth_client.post(f"/api/v1/outlines/guided/{draft_id}/depth", json={"depth_type": "comprehensive"})
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_depth_choice_accepts_freeform_slug(auth_client: AsyncClient, monkeypatch):
    """AI 自由生成的档位 slug(非旧枚举值)可正常选择; 合法性 = 缓存成员而非枚举。"""
    events: list[str] = []
    _stub_agent_turn(monkeypatch, events)

    async def fake_start(draft_id: UUID, user_id: UUID) -> bool:
        events.append("generation")
        return True

    monkeypatch.setattr("app.api.v1.guided_outlines.start_outline_generation", fake_start)
    free_options = [
        {
            "depth_type": "exam_sprint",
            "label": "考点速通",
            "description": "只背高频考点",
            "estimated_duration": "2-3 周",
        },
        {
            "depth_type": "daily_working",
            "label": "日常应用",
            "description": "覆盖日常操作",
            "estimated_duration": "1-2 个月",
        },
        {"depth_type": "deep_mastery", "label": "深度掌握", "description": "原理级理解", "estimated_duration": "半年"},
    ]
    draft_id = await _seed_full_draft(depth_type=None, depth_options=free_options)

    resp = await auth_client.post(f"/api/v1/outlines/guided/{draft_id}/depth", json={"depth_type": "exam_sprint"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["draft"]["depth_type"] == "exam_sprint"
    assert events == ["generation"]

    # 不在缓存内的 slug(包括旧枚举值)一律 400 — 校验语义与枚举时代一致
    resp = await auth_client.post(f"/api/v1/outlines/guided/{draft_id}/depth", json={"depth_type": "fundamental"})
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_commit_delegates_checkpoint_to_funded_service(auth_client: AsyncClient, monkeypatch):
    """commit 端点: 备注检查点轮先于物化(失败也不阻塞, 顺序仍保证)。"""
    events: list[str] = []

    async def fake_memo(draft_id: UUID, user_id: UUID) -> None:
        events.append("memo")

    async def fake_commit(db, draft_id: UUID, user_id: UUID):
        events.append("commit")
        msg = "打桩: 不真正物化"
        raise ValueError(msg)

    monkeypatch.setattr("app.services.guided_outline_agent.run_memo_round", fake_memo)
    monkeypatch.setattr("app.api.v1.guided_outlines.commit_guided_draft", fake_commit)
    draft_id = await _seed_full_draft()
    resp = await auth_client.post(f"/api/v1/outlines/guided/{draft_id}/commit")
    assert resp.status_code == 409
    assert events == ["commit"]


@pytest.mark.asyncio
async def test_kp_note_and_preferences(auth_client: AsyncClient, monkeypatch):
    _stub_agent_turn(monkeypatch)
    draft_id = await _seed_full_draft()
    async with async_session_factory() as db:
        draft = (await db.execute(select(GuidedOutlineDraft).where(GuidedOutlineDraft.id == draft_id))).scalar_one()
        kp_id = draft.chapters_json[0]["knowledge_points"][0]["id"]

    resp = await auth_client.post(
        f"/api/v1/outlines/guided/{draft_id}/kp-note",
        json={"kp_id": kp_id, "user_note": "多讲实战"},
    )
    assert resp.status_code == 200, resp.text
    kp = resp.json()["draft"]["chapters"][0]["knowledge_points"][0]
    assert kp["user_note"] == "多讲实战"

    resp = await auth_client.post(
        f"/api/v1/outlines/guided/{draft_id}/preferences",
        json={"style_tags": ["轻松幽默"], "style_note": "别太严肃", "general_notes": ["记性差"]},
    )
    assert resp.status_code == 200
    prefs = resp.json()["draft"]["preferences"]
    assert prefs["style_tags"] == ["轻松幽默"] and prefs["style_note"] == "别太严肃"

    # 不存在的 KP → 404
    resp = await auth_client.post(
        f"/api/v1/outlines/guided/{draft_id}/kp-note", json={"kp_id": str(uuid4()), "user_note": "x"}
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_retry_requires_failure(auth_client: AsyncClient, monkeypatch):
    _stub_agent_turn(monkeypatch)
    draft_id = await _seed_full_draft()
    resp = await auth_client.post(f"/api/v1/outlines/guided/{draft_id}/retry-generation", json={})
    assert resp.status_code == 409

    # 标记失败后可重试(生成函数打桩, 避免真实 AI)
    async def fake_retry(d: UUID, u: UUID, chapter_index=None) -> bool:
        return True

    monkeypatch.setattr("app.api.v1.guided_outlines.retry_chapter_generation", fake_retry)
    async with async_session_factory() as db:
        draft = (await db.execute(select(GuidedOutlineDraft).where(GuidedOutlineDraft.id == draft_id))).scalar_one()
        draft.generation_status = "failed"
        await db.commit()
    resp = await auth_client.post(f"/api/v1/outlines/guided/{draft_id}/retry-generation", json={})
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_committed_draft_mutations_rejected(auth_client: AsyncClient, monkeypatch):
    _stub_agent_turn(monkeypatch)
    draft_id = await _seed_full_draft()
    async with async_session_factory() as db:
        draft = (await db.execute(select(GuidedOutlineDraft).where(GuidedOutlineDraft.id == draft_id))).scalar_one()
        draft.status = "committed"
        await db.commit()
    for path, body in [
        ("chat", {"message": "hi"}),
        ("minutes", {"daily_minutes": 30}),
        ("preferences", {"style_tags": [], "style_note": None, "general_notes": []}),
        ("restart", None),
        ("commit", None),
    ]:
        resp = await auth_client.post(f"/api/v1/outlines/guided/{draft_id}/{path}", json=body or {})
        assert resp.status_code == 409, f"{path} -> {resp.status_code}"


# ---------------------------------------------------------------------------
# chat 冒烟(真实 AI)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_chat_smoke_controlled_sdk(auth_client: AsyncClient, monkeypatch):
    """真实 AI 回合: 回复必须符合输出契约并作为 ai 消息落库(不断言具体文案)。"""
    from tests.mock_provider import text_client

    client = text_client(monkeypatch, "可以从棋盘和落子的基本规则开始。你希望侧重了解规则，还是尽快与朋友实战？")
    draft_id = (await auth_client.post("/api/v1/outlines/guided/start")).json()["draft"]["id"]
    resp = await auth_client.post(
        f"/api/v1/outlines/guided/{draft_id}/chat", json={"message": "我想学围棋, 完全零基础"}
    )
    await client.close()
    assert resp.status_code == 200, resp.text
    data = resp.json()
    roles = [m["role"] for m in data["messages"]]
    assert roles[0] == "ai"  # intro
    assert "user" in roles
    assert roles[-1] == "ai"
    last = data["messages"][-1]
    assert len(last["content"]) > 0
    # 用户消息原样落库
    user_msgs = [m["content"] for m in data["messages"] if m["role"] == "user"]
    assert "我想学围棋, 完全零基础" in user_msgs


@pytest.mark.asyncio
async def test_messages_seq_increases(auth_client: AsyncClient, monkeypatch):
    _stub_agent_turn(monkeypatch)
    draft_id = (await auth_client.post("/api/v1/outlines/guided/start")).json()["draft"]["id"]
    await auth_client.post(f"/api/v1/outlines/guided/{draft_id}/minutes", json={"daily_minutes": 15})
    async with async_session_factory() as db:
        msgs = (
            (
                await db.execute(
                    select(GuidedOutlineMessage)
                    .where(GuidedOutlineMessage.draft_id == UUID(draft_id))
                    .order_by(GuidedOutlineMessage.seq)
                )
            )
            .scalars()
            .all()
        )
    seqs = [m.seq for m in msgs]
    assert seqs == list(range(1, len(seqs) + 1))


@pytest.mark.asyncio
async def test_failed_chat_retry_and_duplicate_request_reuse_user_message(auth_client, monkeypatch):
    from app.services.ai_call import AIResponseError

    draft_id = (await auth_client.post("/api/v1/outlines/guided/start")).json()["draft"]["id"]
    path = f"/api/v1/outlines/guided/{draft_id}"
    request_id = str(uuid4())

    async def fail(*args):
        raise AIResponseError("test failure")

    monkeypatch.setattr("app.api.v1.guided_outlines.run_agent_turn", fail)
    body = {"message": "你好", "request_id": request_id}
    failed = await auth_client.post(f"{path}/chat", json=body)
    assert failed.status_code == 502
    saved = (await auth_client.get(path)).json()
    assert saved["turn"]["status"] == "failed"
    assert len([m for m in saved["messages"] if m["role"] == "user"]) == 1
    calls = _stub_agent_turn(monkeypatch)
    retried = await auth_client.post(f"{path}/retry-chat", json={"message_id": saved["turn"]["message_id"]})
    assert retried.status_code == 200, retried.text
    assert retried.json()["turn"]["status"] == "succeeded"
    assert len([m for m in retried.json()["messages"] if m["role"] == "user"]) == 1
    repeated = await auth_client.post(f"{path}/chat", json=body)
    assert repeated.json() == retried.json()
    assert len(calls) == 1
