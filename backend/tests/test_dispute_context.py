"""问一问知识点上下文服务测试 (dispute_context) + 追问 Agent 路径测试。

覆盖:
- build_kp_learning_context: 学习快照注入、参考链接开关与工具说明开关
- Agent 工具文本: 用户与知识点范围隔离、状态过滤、id 校验
  (原始数据工具 list_voice_chats / read_voice_chat_transcript 共享自 lesson_learner_context)
- dispute._chat_with_kp_tools: mock 模型 (工具轮 -> JSON 收尾 / 非法 JSON 驳回重跑 /
  web_fetch 联网轮)

约定: 纯 async; 每个测试前清理数据, 测试后释放连接池 (asyncpg 约定)。
"""

import json
from datetime import date, timedelta
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from app.core.clock import now
from app.core.database import async_session_factory, engine
from app.models.easy_lesson import EasyLesson
from app.models.knowledge_point import KnowledgePoint
from app.models.kp_snapshot import KpLearningSnapshot
from app.models.outline import Outline
from app.models.user import User
from app.models.voice_chat import VoiceChatMessage, VoiceChatSession
from app.services import dispute as dispute_service
from app.services import material_grounding, web_tools
from app.services.dispute_context import (
    build_kp_learning_context,
    list_easy_lessons_text,
    read_easy_lesson_script_text,
)
from app.services.lesson_learner_context import (
    list_voice_chats_text,
    read_voice_chat_transcript_text,
)
from app.services.model_resolver import ResolvedAICall
from openai import AsyncOpenAI
from sqlalchemy import delete, select

_TEST_USER_A = "dispute_ctx_test_a"
_TEST_USER_B = "dispute_ctx_test_b"

_SNAPSHOT_TEXT = (
    "掌握趋势: 稳步向好\n薄弱点与误区: 复利与单利的计息基数混淆\n已覆盖内容: 语音讨论与课堂讲解\n未解决疑惑: 暂无"
)


async def _purge_users(usernames: list[str]) -> None:
    async with async_session_factory() as db:
        for username in usernames:
            user_result = await db.execute(select(User).where(User.username == username))
            user = user_result.scalar_one_or_none()
            if user is not None:
                session_ids = select(VoiceChatSession.id).where(VoiceChatSession.user_id == user.id)
                await db.execute(delete(VoiceChatMessage).where(VoiceChatMessage.session_id.in_(session_ids)))
                await db.execute(delete(VoiceChatSession).where(VoiceChatSession.user_id == user.id))
                await db.execute(delete(EasyLesson).where(EasyLesson.user_id == user.id))
                await db.execute(delete(KpLearningSnapshot).where(KpLearningSnapshot.user_id == user.id))
                outline_ids = select(Outline.id).where(Outline.user_id == user.id)
                await db.execute(delete(KnowledgePoint).where(KnowledgePoint.outline_id.in_(outline_ids)))
                await db.execute(delete(Outline).where(Outline.user_id == user.id))
                await db.execute(delete(User).where(User.id == user.id))
        await db.commit()


async def _purge_test_data() -> None:
    await _purge_users([_TEST_USER_A, _TEST_USER_B])


@pytest_asyncio.fixture(autouse=True)
async def _clean():
    await _purge_test_data()
    yield
    await _purge_test_data()
    await engine.dispose()


@pytest_asyncio.fixture
async def seeded() -> dict:
    """两个用户各自的大纲/知识点; A 名下: 学习快照 + 两条已摘要语音会话(带消息) +
    一条未摘要会话 + 一节就绪课堂(带摘要与文稿) + 一节准备中课堂; B 名下同知识点数据用于范围隔离。"""
    async with async_session_factory() as db:
        user_a = User(password_hash="disabled-test-account", id=uuid4(), username=_TEST_USER_A, nickname="上下文A")
        user_b = User(password_hash="disabled-test-account", id=uuid4(), username=_TEST_USER_B, nickname="上下文B")
        db.add_all([user_a, user_b])
        await db.flush()

        outline_a = Outline(id=uuid4(), user_id=user_a.id, domain="金融")
        outline_b = Outline(id=uuid4(), user_id=user_b.id, domain="金融")
        db.add_all([outline_a, outline_b])
        await db.flush()

        kp_a = KnowledgePoint(
            id=uuid4(),
            outline_id=outline_a.id,
            title="复利",
            description="复利计算",
            chapter_index=1,
            order_index=1,
            reference_links=[{"url": "https://fin.example.com/compound", "note": "复利计算页, 涉及最新利率数据时用"}],
        )
        kp_b = KnowledgePoint(
            id=uuid4(), outline_id=outline_b.id, title="复利", description="复利计算", chapter_index=1, order_index=1
        )
        db.add_all([kp_a, kp_b])
        await db.flush()

        # A: 学习快照 (唯一注入的摘要)
        snapshot_a = KpLearningSnapshot(
            id=uuid4(),
            user_id=user_a.id,
            kp_id=kp_a.id,
            summary=_SNAPSHOT_TEXT,
            summary_status="ready",
        )
        db.add(snapshot_a)

        # A: 较旧一次已摘要语音会话
        chat_old = VoiceChatSession(
            id=uuid4(),
            user_id=user_a.id,
            outline_id=outline_a.id,
            kp_id=kp_a.id,
            style="buddy",
            status="ended",
            turn_count=3,
            ended_at=now() - timedelta(days=2),
            summary_status="ready",
            summary="旧会话: 用户初步了解了复利公式。",
            summary_generated_at=now() - timedelta(days=2),
        )
        # A: 最新一次已摘要语音会话
        chat_new = VoiceChatSession(
            id=uuid4(),
            user_id=user_a.id,
            outline_id=outline_a.id,
            kp_id=kp_a.id,
            style="mentor",
            status="ended",
            turn_count=5,
            ended_at=now() - timedelta(days=1),
            summary_status="ready",
            summary="新会话: 用户对复利与单利混淆点仍有疑问。",
            summary_generated_at=now() - timedelta(days=1),
        )
        # A: 已结束但摘要未生成 (原始索引仍可见 — 工具返回原始数据, 不依赖摘要)
        chat_pending = VoiceChatSession(
            id=uuid4(),
            user_id=user_a.id,
            outline_id=outline_a.id,
            kp_id=kp_a.id,
            status="ended",
            turn_count=1,
            ended_at=now(),
            summary_status="pending",
        )
        # B: 同标题知识点下的会话 (范围隔离)
        chat_b = VoiceChatSession(
            id=uuid4(),
            user_id=user_b.id,
            outline_id=outline_b.id,
            kp_id=kp_b.id,
            status="ended",
            turn_count=2,
            ended_at=now(),
            summary_status="ready",
            summary="B用户的私有会话摘要。",
        )
        db.add_all([chat_old, chat_new, chat_pending, chat_b])
        await db.flush()
        db.add(VoiceChatMessage(session_id=chat_new.id, turn_index=1, role="user", content="复利和单利到底差在哪?"))
        db.add(VoiceChatMessage(session_id=chat_new.id, turn_index=1, role="assistant", content="差在计息基数。"))
        db.add(VoiceChatMessage(session_id=chat_pending.id, turn_index=1, role="user", content="待摘要提问"))

        # A: 就绪课堂 (带文稿与摘要) + 准备中课堂
        lesson_ready = EasyLesson(
            id=uuid4(),
            user_id=user_a.id,
            outline_id=outline_a.id,
            kp_id=kp_a.id,
            status="ready",
            script_text="欢迎来到轻松一课。今天我们讲复利, 利滚利的威力很大。",
            word_count=25,
            duration_seconds=60,
            lesson_date=date.today() - timedelta(days=1),
            summary_status="ready",
            summary="本课用雪球类比讲解复利增长。",
            listened_at=now() - timedelta(hours=12),
        )
        lesson_preparing = EasyLesson(
            id=uuid4(),
            user_id=user_a.id,
            outline_id=outline_a.id,
            kp_id=kp_a.id,
            status="preparing",
            lesson_date=date.today(),
        )
        # B: 私有课堂
        lesson_b = EasyLesson(
            id=uuid4(),
            user_id=user_b.id,
            outline_id=outline_b.id,
            kp_id=kp_b.id,
            status="ready",
            script_text="B用户的私有课堂文稿。",
            word_count=10,
            duration_seconds=30,
            lesson_date=date.today(),
            summary_status="ready",
            summary="B私有课堂摘要。",
        )
        db.add_all([lesson_ready, lesson_preparing, lesson_b])
        await db.commit()

        return {
            "user_a": user_a.id,
            "user_b": user_b.id,
            "kp_a": kp_a.id,
            "kp_b": kp_b.id,
            "chat_old": chat_old.id,
            "chat_new": chat_new.id,
            "chat_pending": chat_pending.id,
            "chat_b": chat_b.id,
            "lesson_ready": lesson_ready.id,
            "lesson_preparing": lesson_preparing.id,
            "lesson_b": lesson_b.id,
        }


# ---------------------------------------------------------------------------
# build_kp_learning_context
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_context_includes_snapshot(seeded):
    """注入块含学习快照 (唯一摘要来源), 带数据标签, 不含单项摘要。"""
    async with async_session_factory() as db:
        ctx = await build_kp_learning_context(db, seeded["user_a"], seeded["kp_a"])

    assert "薄弱点与误区: 复利与单利的计息基数混淆" in ctx
    assert "<kp_learning_snapshot>" in ctx
    # 单项摘要不再直接注入
    assert "新会话: 用户对复利与单利混淆点仍有疑问。" not in ctx
    assert "本课用雪球类比讲解复利增长。" not in ctx
    # 默认不带工具说明 (问候语场景)
    assert "## Tools" not in ctx
    # 自带首部换行 (模板占位符约定)
    assert ctx.startswith("\n")


@pytest.mark.asyncio
async def test_context_tools_guide_flag(seeded):
    """include_tools_guide=True 时附带学员历史四工具与联网两工具的说明。"""
    async with async_session_factory() as db:
        ctx = await build_kp_learning_context(db, seeded["user_a"], seeded["kp_a"], include_tools_guide=True)

    assert "## Tools" in ctx
    assert "list_voice_chats" in ctx
    assert "read_voice_chat_transcript" in ctx
    assert "list_easy_lessons" in ctx
    assert "read_easy_lesson_script" in ctx
    assert "web_search" in ctx
    assert "web_fetch" in ctx
    assert "<reference_links>" in ctx  # 指南提到参考链接块优先
    # 摘要型工具已移除
    assert "query_voice_chat_summaries" not in ctx


@pytest.mark.asyncio
async def test_context_reference_links_flag(seeded):
    """参考链接块仅在 include_reference_links=True 时注入 (追问轮), 默认 (问候轮) 不注入。"""
    async with async_session_factory() as db:
        default_ctx = await build_kp_learning_context(db, seeded["user_a"], seeded["kp_a"])
        refs_ctx = await build_kp_learning_context(db, seeded["user_a"], seeded["kp_a"], include_reference_links=True)

    assert "<reference_links>" not in default_ctx
    assert "https://fin.example.com/compound" not in default_ctx
    assert "<reference_links>" in refs_ctx
    assert "https://fin.example.com/compound — 复利计算页, 涉及最新利率数据时用" in refs_ctx
    # 组合顺序: 快照在前, 参考链接在后
    assert refs_ctx.index("<kp_learning_snapshot>") < refs_ctx.index("<reference_links>")
    # 他人查询不渲染 (所有权过滤)
    async with async_session_factory() as db:
        other_ctx = await build_kp_learning_context(db, seeded["user_b"], seeded["kp_a"], include_reference_links=True)
    assert "<reference_links>" not in other_ctx


@pytest.mark.asyncio
async def test_context_empty_without_data_or_tools(seeded):
    """无快照且不启用工具时返回空串; 启用工具时返回占位说明与工具指南。"""
    empty_kp = uuid4()
    async with async_session_factory() as db:
        ctx = await build_kp_learning_context(db, seeded["user_a"], empty_kp)
        assert ctx == ""
        ctx_tools = await build_kp_learning_context(db, seeded["user_a"], empty_kp, include_tools_guide=True)
    assert "## Tools" in ctx_tools
    assert "暂无学习快照记录" in ctx_tools


@pytest.mark.asyncio
async def test_context_snapshot_not_ready_hidden(seeded):
    """快照未 ready 时不注入 (视为无快照)。"""
    async with async_session_factory() as db:
        snap = (
            await db.execute(
                select(KpLearningSnapshot).where(
                    KpLearningSnapshot.user_id == seeded["user_a"], KpLearningSnapshot.kp_id == seeded["kp_a"]
                )
            )
        ).scalar_one()
        snap.summary_status = "generating"
        await db.commit()
        ctx = await build_kp_learning_context(db, seeded["user_a"], seeded["kp_a"])
    assert ctx == ""


# ---------------------------------------------------------------------------
# Agent 工具文本 (原始数据)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_voice_chats_text_scope_and_order(seeded):
    """原始索引含全部已结束会话(最新在前, 带 session_id), 排除他人数据; 不依赖摘要状态。"""
    async with async_session_factory() as db:
        text = await list_voice_chats_text(db, seeded["user_a"], seeded["kp_a"])

    assert f"session_id={seeded['chat_new']}" in text
    assert f"session_id={seeded['chat_old']}" in text
    # 未摘要的已结束会话也在原始索引中
    assert f"session_id={seeded['chat_pending']}" in text
    assert str(seeded["chat_b"]) not in text
    assert text.index(str(seeded["chat_new"])) < text.index(str(seeded["chat_old"]))  # 最新在前
    assert "<voice_chat_index>" in text
    assert "导师模式" in text
    # 索引不含摘要文本
    assert "新会话: 用户对复利与单利混淆点仍有疑问。" not in text


@pytest.mark.asyncio
async def test_list_voice_chats_text_empty(seeded):
    async with async_session_factory() as db:
        text = await list_voice_chats_text(db, seeded["user_a"], uuid4())
    assert text == "(该知识点暂无对答如流会话)"


@pytest.mark.asyncio
async def test_read_voice_chat_transcript_text(seeded):
    """按 session_id 读取原始转写; 越权/非法 id 返回提示文本。"""
    async with async_session_factory() as db:
        text = await read_voice_chat_transcript_text(db, seeded["user_a"], seeded["kp_a"], str(seeded["chat_new"]))
        assert "复利和单利到底差在哪?" in text
        assert "<voice_chat_transcript>" in text

        # 他人会话
        denied = await read_voice_chat_transcript_text(db, seeded["user_a"], seeded["kp_a"], str(seeded["chat_b"]))
        assert denied.startswith("(未找到该会话")

        # 非法 UUID
        invalid = await read_voice_chat_transcript_text(db, seeded["user_a"], seeded["kp_a"], "not-a-uuid")
        assert "不是合法 UUID" in invalid


@pytest.mark.asyncio
async def test_list_easy_lessons_text(seeded):
    """课堂清单只含本人本知识点的就绪课堂, 携带 lesson_id 与收听标记, 不含摘要。"""
    async with async_session_factory() as db:
        text = await list_easy_lessons_text(db, seeded["user_a"], seeded["kp_a"])

    assert f"lesson_id={seeded['lesson_ready']}" in text
    assert str(seeded["lesson_preparing"]) not in text
    assert str(seeded["lesson_b"]) not in text
    assert "用户已收听" in text
    # 摘要不再出现在工具返回中 (摘要归 prompt 快照, 工具只查原始数据)
    assert "本课用雪球类比讲解复利增长。" not in text


@pytest.mark.asyncio
async def test_read_easy_lesson_script_text(seeded):
    """按 lesson_id 读取完整文稿; 越权/非法 id 返回提示文本。"""
    async with async_session_factory() as db:
        text = await read_easy_lesson_script_text(db, seeded["user_a"], seeded["kp_a"], str(seeded["lesson_ready"]))
        assert "欢迎来到轻松一课" in text
        assert "<lesson_script>" in text

        # 他人课堂
        denied = await read_easy_lesson_script_text(db, seeded["user_a"], seeded["kp_a"], str(seeded["lesson_b"]))
        assert denied.startswith("(未找到该课堂")

        # 未就绪课堂
        preparing = await read_easy_lesson_script_text(
            db, seeded["user_a"], seeded["kp_a"], str(seeded["lesson_preparing"])
        )
        assert preparing.startswith("(未找到该课堂")

        # 非法 UUID
        invalid = await read_easy_lesson_script_text(db, seeded["user_a"], seeded["kp_a"], "not-a-uuid")
        assert "不是合法 UUID" in invalid


# ---------------------------------------------------------------------------
# 追问 Agent 路径 (_chat_with_kp_tools)
# ---------------------------------------------------------------------------


def _mock_response(content="", tool_calls=None, total_tokens=10):
    resp = MagicMock()
    choice = MagicMock()
    message = MagicMock()
    message.content = content
    message.tool_calls = tool_calls
    message.reasoning_content = None
    choice.message = message
    resp.choices = [choice]
    resp.usage = MagicMock()
    resp.usage.total_tokens = total_tokens
    return resp


def _mock_tool_call(call_id, func_name, func_args):
    tc = MagicMock()
    tc.id = call_id
    tc.function = MagicMock()
    tc.function.name = func_name
    tc.function.arguments = json.dumps(func_args) if isinstance(func_args, dict) else func_args
    return tc


def _patch_resolver(monkeypatch, mock_client, *, thinking=False):
    async def fake_resolve(db, user_id, function_point, temperature):
        assert function_point == "dispute_chat"
        return ResolvedAICall(client=mock_client, model="fake-model", temperature=temperature, enable_thinking=thinking)

    monkeypatch.setattr(dispute_service, "resolve_ai_call", fake_resolve)


def _assert_final_request(request):
    assert "tools" not in request
    assert "tool_choice" not in request
    assert not request.get("extra_body", request).get("enable_search")
    response_format = request["response_format"]
    assert response_format["type"] == "json_schema"
    definition = response_format["json_schema"]
    assert definition["name"] == "FollowUpResponse"
    assert definition["strict"] is True
    schema = definition["schema"]
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"]) == {"response", "off_topic"}
    assert schema["properties"]["response"]["type"] == "string"
    assert schema["properties"]["response"]["minLength"] == 1
    assert schema["properties"]["off_topic"]["type"] == "boolean"
    assert all(m.get("content") != "READY" for m in request["messages"] if m["role"] == "assistant")


@pytest.mark.asyncio
async def test_chat_with_kp_tools_tool_round_then_json(seeded, monkeypatch):
    """模型先调用 list_voice_chats, 再给出 JSON 收尾。"""
    mock_client = MagicMock()
    final_json = '{"response": "根据你上次的语音对话, 混淆点在计息基数。", "off_topic": false}'
    resp_tool = _mock_response(tool_calls=[_mock_tool_call("tc1", "list_voice_chats", {})])
    resp_final = _mock_response(content=final_json)
    ready = _mock_response(content="READY")
    mock_client.chat.completions.create = AsyncMock(side_effect=[resp_tool, ready, resp_final])
    _patch_resolver(monkeypatch, mock_client)

    messages = [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "我上次语音聊到哪了?"},
    ]
    async with async_session_factory() as db:
        result = await dispute_service._chat_with_kp_tools(db, seeded["user_a"], seeded["kp_a"], messages)

    assert result.response == "根据你上次的语音对话, 混淆点在计息基数。"
    assert result.off_topic is False
    first_kwargs, after_tool, final = [call.kwargs for call in mock_client.chat.completions.create.await_args_list]
    assert "response_format" not in first_kwargs
    assert "response_format" not in after_tool
    tool_names = {t["function"]["name"] for t in first_kwargs["tools"]}
    assert tool_names == {
        "list_voice_chats",
        "read_voice_chat_transcript",
        "list_easy_lessons",
        "read_easy_lesson_script",
        "web_search",
        "web_fetch",
    }
    assert messages[1] in first_kwargs["messages"]
    assert after_tool["tools"] == first_kwargs["tools"]
    _assert_final_request(final)
    tool_msgs = [m for m in final["messages"] if m.get("role") == "tool"]
    assert len(tool_msgs) == 1
    assert tool_msgs[0]["tool_call_id"] == "tc1"
    assert f"session_id={seeded['chat_new']}" in tool_msgs[0]["content"]


@pytest.mark.asyncio
async def test_chat_with_kp_tools_thinking_stream_sends_final_schema(seeded, monkeypatch):
    """用 SDK 发出流式 HTTP 请求，记录工具轮和严格收尾两种报文。"""
    requests = []
    final_json = '{"response":"这与本题讨论的利息无关。","off_topic":true}'

    def stream_response(request):
        body = json.loads(request.content)
        requests.append(body)
        content = "READY" if len(requests) == 1 else final_json
        chunk = {
            "id": "follow-up-test",
            "created": 1,
            "model": body["model"],
            "object": "chat.completion.chunk",
            "choices": [{"index": 0, "delta": {"content": content}, "finish_reason": "stop"}],
        }
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            text="data: " + json.dumps(chunk) + "\n\ndata: [DONE]\n\n",
        )

    async with AsyncOpenAI(
        api_key="test",
        base_url="https://example.test/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(stream_response)),
    ) as client:
        _patch_resolver(monkeypatch, client, thinking=True)
        messages = [{"role": "system", "content": "sp"}, {"role": "user", "content": "聊聊天气吧。"}]
        async with async_session_factory() as db:
            result = await dispute_service._chat_with_kp_tools(db, seeded["user_a"], seeded["kp_a"], messages)

    assert result.off_topic is True
    assert result.response == "这与本题讨论的利息无关。"
    planner, final = requests
    assert planner["tools"] and "response_format" not in planner
    for request in requests:
        assert request["stream"] is True
        assert request["enable_thinking"] is True
    _assert_final_request(final)


@pytest.mark.asyncio
async def test_chat_with_kp_tools_invalid_json_rejected_then_accepted(seeded, monkeypatch):
    """连续两次结构校验失败后，在最终调用阶段内纠正，不重复查询工具。"""
    mock_client = MagicMock()
    resp_bad = _mock_response(content="我认为答案是显然的。")
    ready = _mock_response(content="READY")
    resp_incomplete = _mock_response(content='{"response": "缺少相关性判断。"}')
    resp_good = _mock_response(content='{"response": "正解。", "off_topic": false}')
    mock_client.chat.completions.create = AsyncMock(side_effect=[ready, resp_bad, resp_incomplete, resp_good])
    _patch_resolver(monkeypatch, mock_client)

    messages = [{"role": "system", "content": "sp"}, {"role": "user", "content": "为什么?"}]
    async with async_session_factory() as db:
        result = await dispute_service._chat_with_kp_tools(db, seeded["user_a"], seeded["kp_a"], messages)

    assert result.response == "正解。"
    planner, first_final, retry_one, retry_two = [c.kwargs for c in mock_client.chat.completions.create.await_args_list]
    assert planner["tools"] and "response_format" not in planner
    for request in (first_final, retry_one, retry_two):
        _assert_final_request(request)
    assert any("off_topic" in m.get("content", "") for m in retry_two["messages"] if m["role"] == "user")


@pytest.mark.asyncio
async def test_chat_with_kp_tools_agent_error_maps_to_ai_response_error(seeded, monkeypatch):
    """API 持续失败 -> AgentError 被转换为 AIResponseError (HTTP 502 中文提示)。"""
    from app.services.ai_call import AIResponseError

    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(side_effect=RuntimeError("connection reset"))
    _patch_resolver(monkeypatch, mock_client)

    messages = [{"role": "system", "content": "sp"}, {"role": "user", "content": "为什么?"}]
    async with async_session_factory() as db:
        try:
            await dispute_service._chat_with_kp_tools(db, seeded["user_a"], seeded["kp_a"], messages)
            raise AssertionError("应抛出 AIResponseError")
        except AIResponseError:
            pass


@pytest.mark.asyncio
async def test_chat_with_kp_tools_evidence_rejection_allows_read_before_next_final(seeded, monkeypatch):
    """结构合法但缺少依据时，允许补读工具；工具结果进入下一次严格输出。"""
    reviews = []

    async def review(text):
        reviews.append(json.loads(text)["response"])
        return [] if reviews[-1] == "已按课堂原文核对。" else ["请先查阅课程资料。"]

    async def configure(runner, *_args, **_kwargs):
        runner.bind_evidence("依据课程资料作答。", review, restrict_web=True)

    monkeypatch.setattr(material_grounding, "configure_agent", configure)
    client = MagicMock()
    ready = _mock_response(content="READY")
    client.chat.completions.create = AsyncMock(
        side_effect=[
            ready,
            _mock_response(content='{"response":"尚未核对。","off_topic":false}'),
            _mock_response(tool_calls=[_mock_tool_call("lesson", "list_easy_lessons", {})]),
            ready,
            _mock_response(content='{"response":"已按课堂原文核对。","off_topic":false}'),
        ]
    )
    _patch_resolver(monkeypatch, client)
    messages = [{"role": "system", "content": "sp"}, {"role": "user", "content": "之前的课程是怎么讲的？"}]
    async with async_session_factory() as db:
        result = await dispute_service._chat_with_kp_tools(db, seeded["user_a"], seeded["kp_a"], messages)

    assert reviews == ["尚未核对。", "已按课堂原文核对。"]
    assert result.response == reviews[-1]
    planner, first_final, read, after_read, final = [c.kwargs for c in client.chat.completions.create.await_args_list]
    for request in (planner, read, after_read):
        assert request["tools"] and "response_format" not in request
    for request in (first_final, final):
        _assert_final_request(request)
    assert any(m["role"] == "tool" and m["tool_call_id"] == "lesson" for m in final["messages"])


@pytest.mark.asyncio
async def test_chat_with_kp_tools_web_fetch_round(seeded, monkeypatch):
    """模型经 web_fetch 抓取参考链接 (MCP 传输层 mock), 工具结果回喂后 JSON 收尾。"""

    async def fake_mcp(endpoint_url, tool_name, args, timeout):
        assert tool_name == "web_fetch"
        return f"MOCK_PAGE of {args['url']}"

    monkeypatch.setattr(web_tools, "_mcp_call", fake_mcp)

    mock_client = MagicMock()
    final_json = '{"response": "根据最新页面, 复利公式没有变化。", "off_topic": false}'
    resp_tool = _mock_response(
        tool_calls=[_mock_tool_call("tcw", "web_fetch", {"url": "https://fin.example.com/compound"})]
    )
    resp_final = _mock_response(content=final_json)
    ready = _mock_response(content="READY")
    mock_client.chat.completions.create = AsyncMock(side_effect=[resp_tool, ready, resp_final])
    _patch_resolver(monkeypatch, mock_client)

    messages = [{"role": "system", "content": "sp"}, {"role": "user", "content": "参考资料里有更新吗?"}]
    async with async_session_factory() as db:
        result = await dispute_service._chat_with_kp_tools(db, seeded["user_a"], seeded["kp_a"], messages)

    assert result.response == "根据最新页面, 复利公式没有变化。"
    assert result.off_topic is False
    final = mock_client.chat.completions.create.await_args_list[-1].kwargs
    _assert_final_request(final)
    tool_msgs = [m for m in final["messages"] if m.get("role") == "tool"]
    assert len(tool_msgs) == 1
    assert tool_msgs[0]["tool_call_id"] == "tcw"
    assert tool_msgs[0]["content"] == "MOCK_PAGE of https://fin.example.com/compound"
