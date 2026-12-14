"""卡片对话 DB/API 测试 (chat 主链 / 结构性隔离红线 / 墓碑 / 清空 / activity)。

AgentRunner 纯 mock (照 test_chapter_kp_agent 手法): 桩捕获 system prompt 与
messages 断言结构性隔离 (上下文不含任何题目信息)。
"""

import uuid
from typing import ClassVar
from uuid import uuid4

import pytest
import pytest_asyncio
from app.core.database import async_session_factory, engine
from app.core.security import get_password_hash
from app.main import app
from app.models.knowledge_card import CardChatConversation, CardChatMessage, KpKnowledgeCard
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.user import User
from app.services import card_chat
from app.services.agent_activity import clear_activity, mark_tool_start
from app.services.agent_runner import AgentResult
from app.services.ai_call import AIResponseError
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

TEMP_PASSWORD = "tmp_pass_123"

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture(autouse=True)
async def _dispose_pool():
    yield
    await engine.dispose()


def _suffix() -> str:
    return uuid.uuid4().hex[:12]


@pytest_asyncio.fixture
async def env():
    """临时用户 + 目标 + KP (含一张 ready 知识卡, 供 prompt 渲染断言)。"""
    username = f"tmp_cc_{_suffix()}"
    async with async_session_factory() as db:
        user = User(username=username, password_hash=get_password_hash(TEMP_PASSWORD), nickname=username)
        db.add(user)
        await db.flush()
        outline = Outline(
            id=uuid.uuid4(),
            user_id=user.id,
            domain=f"cc{_suffix()}",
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
            title=f"卡片对话知识点{_suffix()}",
            description="用于卡片对话测试的知识描述标记文案",
            order_index=0,
            mastery_tag="unknown",
        )
        db.add(kp)
        await db.flush()
        db.add(
            KpKnowledgeCard(
                kp_id=kp.id,
                user_id=user.id,
                status="ready",
                card_json={
                    "version": 1,
                    "one_liner": "测试卡片一句话 UNIQUECARDMARKER",
                    "key_terms": ["术语"],
                    "sections": [{"heading": "是什么", "body_markdown": "卡片正文"}],
                },
            )
        )
        await db.commit()
        payload = {
            "user_id": user.id,
            "username": username,
            "kp_id": kp.id,
            "outline_id": outline.id,
        }
    yield payload
    from app.services.account_service import delete_account

    async with async_session_factory() as db:
        row = (await db.execute(select(User).where(User.id == payload["user_id"]))).scalar_one_or_none()
        if row is not None:
            await delete_account(db, row)
            await db.commit()


@pytest_asyncio.fixture
async def client(env):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        resp = await c.post("/api/v1/auth/login", json={"username": env["username"], "password": TEMP_PASSWORD})
        assert resp.status_code == 200, resp.text
        c.headers["Authorization"] = f"Bearer {resp.json()['access_token']}"
        yield c


class FakeRunner:
    """AgentRunner 桩: 捕获 messages/工具注册, run 返回固定 JSON 契约正文。"""

    instances: ClassVar[list["FakeRunner"]] = []
    raise_next: ClassVar[bool] = False

    def __init__(self, **kwargs):
        self.tools: dict[str, object] = {}
        self.run_kwargs: dict = {}
        FakeRunner.instances.append(self)

    def register_tool(self, name, description, param_schema, handler):
        self.tools[name] = handler

    async def run(self, messages, max_iterations, temperature, completion_check=None, **kwargs):
        self.run_kwargs = {"messages": messages, "max_iterations": max_iterations}
        if FakeRunner.raise_next:
            FakeRunner.raise_next = False
            raise AIResponseError("桩抛错")
        if completion_check:
            assert await completion_check('{"response": "桩回复"}') is None
        return AgentResult(
            final_text=f'{{"response": "桩回复: 共{len(messages)}条消息"}}',
            iterations=1,
            total_tokens=10,
            completion_rounds=0,
        )


@pytest.fixture(autouse=True)
def _reset_runner():
    FakeRunner.instances = []
    FakeRunner.raise_next = False
    yield


@pytest.fixture
def stub_agent(monkeypatch):
    monkeypatch.setattr(card_chat, "AgentRunner", FakeRunner)
    return FakeRunner


async def _conversation(kp_id) -> CardChatConversation | None:
    async with async_session_factory() as db:
        return (
            await db.execute(select(CardChatConversation).where(CardChatConversation.kp_id == kp_id))
        ).scalar_one_or_none()


async def _messages_of(kp_id) -> list[CardChatMessage]:
    async with async_session_factory() as db:
        conv = await _conversation(kp_id)
        if conv is None:
            return []
        rows = (
            (
                await db.execute(
                    select(CardChatMessage)
                    .where(CardChatMessage.conversation_id == conv.id)
                    .order_by(CardChatMessage.seq)
                )
            )
            .scalars()
            .all()
        )
        return list(rows)


# --- chat 主链 ---


async def test_chat_creates_conversation_and_seqs(client, env, stub_agent):
    resp = await client.post(
        f"/api/v1/knowledge-cards/{env['kp_id']}/chat", json={"request_id": str(uuid4()), "message": "什么是空安全?"}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [m["seq"] for m in body["messages"]] == [1, 2]
    assert body["messages"][0]["role"] == "user"
    assert body["messages"][1]["role"] == "ai"
    assert body["revision"] == 0
    assert body["card"]["one_liner"] == "测试卡片一句话 UNIQUECARDMARKER"

    resp = await client.post(
        f"/api/v1/knowledge-cards/{env['kp_id']}/chat", json={"request_id": str(uuid4()), "message": "再问一句"}
    )
    assert [m["seq"] for m in resp.json()["messages"]] == [1, 2, 3, 4]

    runner = stub_agent.instances[0]
    assert set(runner.tools) >= {
        "list_voice_chats",
        "read_voice_chat_transcript",
        "list_easy_lessons",
        "read_easy_lesson_script",
        "web_search",
        "web_fetch",
        "update_current_knowledge_card",
    }


async def test_structural_isolation_red_line(client, env, stub_agent):
    """上下文纯 KP 作用域: 含卡片正文与 KP 描述, 不含任何题目特征。"""
    resp = await client.post(
        f"/api/v1/knowledge-cards/{env['kp_id']}/chat", json={"request_id": str(uuid4()), "message": "这题怎么做?"}
    )
    assert resp.status_code == 200
    system = stub_agent.instances[0].run_kwargs["messages"][0]["content"]
    assert "UNIQUECARDMARKER" in system  # 卡片正文注入
    assert "<current_card_data>" in system
    assert '"version": 1' in system
    assert "给这个节点补一个例子" in system
    assert "update_current_knowledge_card" in system
    assert "用于卡片对话测试的知识描述标记文案" in system
    # 题目特征标记: 本 KP 无任何 Question/Response 行且流程禁止查询 —
    # 若未来误注入题目上下文, 这些断言即红
    assert "以下哪项描述是正确的" not in system
    assert "standard_answer" not in system
    assert stub_agent.instances[0].run_kwargs["messages"][1:-1] == []  # 首轮无历史


async def test_failed_turn_leaves_sequence_gap_and_allows_retry(client, env, stub_agent):
    stub_agent.raise_next = True
    resp = await client.post(
        f"/api/v1/knowledge-cards/{env['kp_id']}/chat", json={"request_id": str(uuid4()), "message": "会失败的一轮"}
    )
    assert resp.status_code == 502
    assert await _messages_of(env["kp_id"]) == []  # 用户消息不落库
    conv = await _conversation(env["kp_id"])
    assert conv is not None and conv.next_seq == 3  # 序号意图独立提交，失败回合不保存消息和用量

    resp = await client.post(
        f"/api/v1/knowledge-cards/{env['kp_id']}/chat", json={"request_id": str(uuid4()), "message": "重试一轮"}
    )
    assert resp.status_code == 200
    assert [m["seq"] for m in resp.json()["messages"]] == [3, 4]


# --- 墓碑可见性 ---


async def test_clear_tombstone_filters_context_and_bundle(client, env, stub_agent):
    await client.post(
        f"/api/v1/knowledge-cards/{env['kp_id']}/chat", json={"request_id": str(uuid4()), "message": "旧问题"}
    )
    resp = await client.post(f"/api/v1/knowledge-cards/{env['kp_id']}/chat/clear")
    assert resp.status_code == 200
    assert resp.json()["cleared_upto_seq"] == 2

    bundle = (await client.get(f"/api/v1/knowledge-cards/{env['kp_id']}")).json()
    assert bundle["conversation"]["messages"] == []
    assert bundle["conversation"]["cleared_upto_seq"] == 2

    resp = await client.post(
        f"/api/v1/knowledge-cards/{env['kp_id']}/chat", json={"request_id": str(uuid4()), "message": "新问题"}
    )
    assert [m["seq"] for m in resp.json()["messages"]] == [3, 4]
    assert stub_agent.instances[-1].run_kwargs["messages"][1:-1] == []  # 墓碑段不进 AI 上下文

    conv = await _conversation(env["kp_id"])
    assert conv is not None and conv.summary_status == "pending"  # 清空翻 stale 供调度器消化


async def test_clear_idempotent_when_empty(client, env):
    resp = await client.post(f"/api/v1/knowledge-cards/{env['kp_id']}/chat/clear")
    assert resp.status_code == 200
    assert resp.json()["cleared_upto_seq"] == 0


# --- agent-activity ---


async def test_agent_activity_endpoint(client, env):
    act_key = card_chat.make_activity_key("card_chat", env["kp_id"])
    mark_tool_start(act_key, "web_search")
    resp = await client.get(f"/api/v1/knowledge-cards/{env['kp_id']}/agent-activity")
    assert resp.status_code == 200
    assert resp.json()["activity"] == "web_search"
    clear_activity(act_key)


@pytest.mark.parametrize("version", [1, 2])
async def test_chat_edits_card_and_returns_authoritative_revision(client, env, monkeypatch, version):
    from app.schemas.ai_response import KnowledgeCardAIResponse

    class EditingRunner(FakeRunner):
        async def run(self, **kwargs):
            assert "update_current_knowledge_card" in self.tools
            assert "set_title" not in self.tools
            await self.tools["update_current_knowledge_card"](
                KnowledgeCardAIResponse(
                    version=version,
                    one_liner="更新后的定义",
                    key_terms=["简洁"],
                    sections=[
                        {"heading": title, "body_markdown": "补充的生活例子"} for title in ["理解", "示例", "应用"]
                    ]
                    if version == 1
                    else [],
                    diagram=None
                    if version == 1
                    else {
                        "kind": "steps",
                        "title": "处理顺序",
                        "steps": [
                            {"label": "先观察", "summary": "确认现象", "detail": "保留这段展开解释"},
                            {"label": "再处理", "summary": "针对原因采取行动"},
                        ],
                    },
                )
            )
            return AgentResult(final_text='{"response":"已补充例子"}', iterations=1, total_tokens=1)

    monkeypatch.setattr(card_chat, "AgentRunner", EditingRunner)
    result = await client.post(
        f"/api/v1/knowledge-cards/{env['kp_id']}/chat", json={"request_id": str(uuid4()), "message": "补充一个生活例子"}
    )
    assert result.status_code == 200, result.text
    assert result.json()["revision"] == 1
    assert result.json()["card"]["one_liner"] == "更新后的定义"
    fetched = await client.get(f"/api/v1/knowledge-cards/{env['kp_id']}")
    assert fetched.json()["revision"] == 1
    assert fetched.json()["card"] == result.json()["card"]
    if version == 2:
        assert fetched.json()["card"]["diagram"]["steps"][0]["detail"] == "保留这段展开解释"


async def test_failed_agent_does_not_commit_staged_card(client, env, monkeypatch):
    from app.schemas.ai_response import KnowledgeCardAIResponse
    from app.services.agent_runner import AgentError

    class FailingRunner(FakeRunner):
        async def run(self, **kwargs):
            await self.tools["update_current_knowledge_card"](
                KnowledgeCardAIResponse(
                    one_liner="不能保存", sections=[{"heading": "示例", "body_markdown": "正文"}] * 3
                )
            )
            raise AgentError("模拟回合失败")

    monkeypatch.setattr(card_chat, "AgentRunner", FailingRunner)
    response = await client.post(
        f"/api/v1/knowledge-cards/{env['kp_id']}/chat", json={"request_id": str(uuid4()), "message": "精简一下"}
    )
    assert response.status_code == 502
    async with async_session_factory() as db:
        card = (await db.execute(select(KpKnowledgeCard).where(KpKnowledgeCard.kp_id == env["kp_id"]))).scalar_one()
        assert card.revision == 0
        assert "UNIQUECARDMARKER" in card.card_json["one_liner"]


async def test_interactive_edit_preserves_version_and_ignores_legacy_icons(client, env, monkeypatch):
    import json

    from app.schemas.ai_response import KnowledgeCardAIResponse

    initial = {
        "version": 2,
        "one_liner": "先听，再确认",
        "key_terms": [],
        "sections": [],
        "key_reminder": "理解不等于赞同",
        "diagram": {
            "kind": "steps",
            "title": "倾听步骤",
            "steps": [
                {"label": "倾听", "summary": "先听完", "detail": "不打断", "icon_id": "listen"},
                {"label": "确认", "summary": "复述重点", "detail": "你担心的是时间不够，对吗？"},
            ],
        },
    }
    async with async_session_factory() as db:
        row = await db.scalar(select(KpKnowledgeCard).where(KpKnowledgeCard.kp_id == env["kp_id"]))
        row.card_json = initial
        await db.commit()

    class EditingRunner(FakeRunner):
        async def run(self, **kwargs):
            system = kwargs["messages"][0]["content"]
            content = json.loads(system.split("<current_card_data>\n")[1].split("\n</current_card_data>")[0])
            expected = json.loads(json.dumps(initial))
            expected["diagram"]["steps"][0].pop("icon_id")
            assert content == expected
            assert "search_assets" not in self.tools
            with pytest.raises(ValueError, match="保留 version=2"):
                await self.tools["update_current_knowledge_card"](
                    KnowledgeCardAIResponse(
                        one_liner="旧版",
                        sections=[{"heading": "一", "body_markdown": "正文"}] * 3,
                    )
                )
            content["diagram"]["steps"][0]["label"] = "专注倾听"
            await self.tools["update_current_knowledge_card"](KnowledgeCardAIResponse(**content))
            return AgentResult(final_text='{"response":"已修改标题"}', iterations=1, total_tokens=1)

    monkeypatch.setattr(card_chat, "AgentRunner", EditingRunner)
    response = await client.post(
        f"/api/v1/knowledge-cards/{env['kp_id']}/chat", json={"request_id": str(uuid4()), "message": "修改标题"}
    )
    assert response.status_code == 200, response.text
    card = response.json()["card"]
    assert card["version"] == 2
    assert card["diagram"]["steps"][0]["label"] == "专注倾听"
    assert "icon_id" not in json.dumps(card)
    assert card["diagram"]["steps"][1]["detail"] == initial["diagram"]["steps"][1]["detail"]


async def test_last_turn_card_edit_can_finish_with_program_confirmation(client, env, monkeypatch):
    from app.schemas.ai_response import KnowledgeCardAIResponse

    class BudgetRunner(FakeRunner):
        async def run(self, **kwargs):
            await self.tools["update_current_knowledge_card"](
                KnowledgeCardAIResponse(
                    version=2,
                    one_liner="精简后的概括",
                    sections=[{"heading": "理解", "body_markdown": "保留必要解释"}],
                )
            )
            assert kwargs["finalize_on_budget"] is True
            assert await kwargs["completion_check"]("") is None
            return AgentResult(final_text="", iterations=12, total_tokens=1)

    monkeypatch.setattr(card_chat, "AgentRunner", BudgetRunner)
    response = await client.post(
        f"/api/v1/knowledge-cards/{env['kp_id']}/chat", json={"request_id": str(uuid4()), "message": "精简这张卡"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["revision"] == 1
    assert response.json()["messages"][-1]["content"] == "已更新知识卡。"
