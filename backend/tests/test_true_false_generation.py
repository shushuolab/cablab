"""判断题 (true_false) 出题路径的 DB 级测试。

模型调用全部 mock (不跑真实 AI): 由模型选择 true_false,
无链接 Agent 路径断言工具/落库形状, Agent 路径断言 completion_check 按判断题契约
驳回 choice 形 JSON。种子走 ORM, 命名带唯一 tag, setup/teardown 清理。
"""

import json
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
import pytest_asyncio
from app.core.database import async_session_factory, engine
from app.models.knowledge_point import KnowledgePoint
from app.models.kp_snapshot import KpLearningSnapshot
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.question import Question
from app.models.user import User
from app.services import agent_activity, question_generator, web_tools
from app.services.model_resolver import ResolvedAICall
from sqlalchemy import delete, select

_TAG = "tf-gen-test"

# AI 违约输出中文答案, 验证 schema validator + 落库二次规范化的双层吸收
_TF_FINAL_JSON = json.dumps(
    {
        "explanation": "结合题设条件与知识点说明正确解法。",
        "type": "true_false",
        "content": {"stem": "气是棋子紧邻的空交叉点。"},
        "standard_answer": "true",
    },
    ensure_ascii=False,
)

_CHOICE_SHAPED_JSON = json.dumps(
    {
        "content": {
            "stem": "关于气的说法, 正确的是?",
            "options": [
                {"label": "A", "text": "气是棋子本身"},
                {"label": "B", "text": "气是棋子紧邻的空交叉点"},
            ],
            "correct_answer": "B",
        },
        "standard_answer": "B",
    },
    ensure_ascii=False,
)


@pytest_asyncio.fixture(autouse=True)
async def _dispose_pool():
    yield
    await engine.dispose()


@pytest.fixture(autouse=True)
def _clear_activity_registry():
    agent_activity._activity.clear()
    yield
    agent_activity._activity.clear()


async def _purge():
    async with async_session_factory() as db:
        old = await db.execute(select(Outline.id).where(Outline.domain == _TAG))
        for (oid,) in old.all():
            kp_ids = select(KnowledgePoint.id).where(KnowledgePoint.outline_id == oid)
            await db.execute(delete(KpLearningSnapshot).where(KpLearningSnapshot.kp_id.in_(kp_ids)))
            await db.execute(delete(Question).where(Question.outline_id == oid))
            await db.execute(delete(Plan).where(Plan.outline_id == oid))
            await db.execute(delete(KnowledgePoint).where(KnowledgePoint.outline_id == oid))
        await db.execute(delete(Outline).where(Outline.domain == _TAG))
        await db.commit()


@pytest_asyncio.fixture
async def seeded():
    """alice + 大纲 + 两个 KP (无链接 / 带参考链接) + plan。"""
    await _purge()
    async with async_session_factory() as db:
        alice = (await db.execute(select(User).where(User.username == "alice"))).scalar_one()
        outline = Outline(id=uuid4(), user_id=alice.id, domain=_TAG, depth_type="fundamental")
        db.add(outline)
        await db.flush()
        kp_plain = KnowledgePoint(
            id=uuid4(),
            outline_id=outline.id,
            chapter_index=0,
            title="气的定义",
            description="气的概念",
            order_index=0,
        )
        kp_refs = KnowledgePoint(
            id=uuid4(),
            outline_id=outline.id,
            chapter_index=0,
            title="气与提子",
            description="气与提子的关系",
            order_index=1,
            reference_links=[{"url": "https://weiqi.example.com/joseki", "note": "定式变化谱, 出题核对用"}],
        )
        plan = Plan(outline_id=outline.id, user_id=alice.id, daily_minutes=30)
        db.add_all([kp_plain, kp_refs, plan])
        await db.commit()
        yield alice.id, kp_plain.id, kp_refs.id, plan.id
    await _purge()


def _patch_common(monkeypatch):
    """embedding / 解析后台任务 / MCP 传输层统一 mock + 强制判断题。"""
    monkeypatch.setattr(
        question_generator,
        "resolve_and_call_ai_embedding",
        AsyncMock(return_value=[0.0] * 2048),
    )
    monkeypatch.setattr(question_generator, "_select_question_type", AsyncMock(return_value="true_false"))
    monkeypatch.setattr(question_generator.get_settings(), "question_dialogue_ratio", 0.0)
    monkeypatch.setattr(question_generator, "_previous_question_variant", AsyncMock(return_value=None))

    async def fake_mcp(endpoint_url, tool_name, args, timeout):
        return f"MOCK_CONTENT {tool_name} {args.get('url', '')}"

    monkeypatch.setattr(web_tools, "_mcp_call", fake_mcp)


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


def _patch_agent_resolver(monkeypatch, mock_client):
    async def fake_resolve(db, user_id, function_point, temperature):
        assert function_point == "question_generation"
        return ResolvedAICall(client=mock_client, model="fake-model", temperature=temperature, enable_thinking=False)

    monkeypatch.setattr(question_generator, "resolve_ai_call", fake_resolve)


@pytest.mark.asyncio
async def test_true_false_no_refs_agent_path(seeded, monkeypatch):
    """无参考链接判断题也挂载工具和平台搜索，答案规范化且无 options 键。"""
    _user_id, kp_plain_id, _kp_refs_id, plan_id = seeded
    _patch_common(monkeypatch)
    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(return_value=_mock_response(content=_TF_FINAL_JSON))
    _patch_agent_resolver(monkeypatch, mock_client)

    async with async_session_factory() as db:
        plan = (await db.execute(select(Plan).where(Plan.id == plan_id))).scalar_one()
        question = await question_generator.generate_question(db, kp_plain_id, plan.user_id, plan.question_strategy)
        await db.commit()

    kwargs = mock_client.chat.completions.create.call_args.kwargs
    assert {t["function"]["name"] for t in kwargs["tools"]} == {"web_search", "web_fetch"}
    assert kwargs["extra_body"]["enable_search"] is False
    prompt = kwargs["messages"][0]["content"]
    assert "true_false" in prompt
    assert "Choose ONE allowed type" in prompt

    assert question.type == "true_false"
    # AI 输出 "正确" 被双层吸收为 canonical "true"
    assert question.standard_answer == "true"
    assert "correct_answer" not in question.content_json
    assert "options" not in question.content_json
    assert question.content_json["stem"] == "气是棋子紧邻的空交叉点。"


@pytest.mark.asyncio
async def test_true_false_agent_rejects_choice_json_then_accepts(seeded, monkeypatch):
    """Agent 路径: choice 形 JSON 被驳回且重试消息带判断题契约, 第二回 T/F JSON 通过。"""
    _user_id, _kp_plain_id, kp_refs_id, plan_id = seeded
    _patch_common(monkeypatch)
    mock_client = MagicMock()
    resp_bad = _mock_response(content=_CHOICE_SHAPED_JSON)
    resp_final = _mock_response(content=_TF_FINAL_JSON)
    mock_client.chat.completions.create = AsyncMock(side_effect=[resp_bad, resp_final])
    _patch_agent_resolver(monkeypatch, mock_client)

    async with async_session_factory() as db:
        plan = (await db.execute(select(Plan).where(Plan.id == plan_id))).scalar_one()
        question = await question_generator.generate_question(db, kp_refs_id, plan.user_id, plan.question_strategy)
        await db.commit()

    assert mock_client.chat.completions.create.call_count == 2
    second_kwargs = mock_client.chat.completions.create.call_args_list[1][1]
    corrections = [m for m in second_kwargs["messages"] if m.get("role") == "user"]
    assert any("must be a single JSON object" in m["content"] for m in corrections)
    # 驳回契约是判断题形状, 不含 options 指引
    assert any("standard_answer" in m["content"] and "true_false" in m["content"] for m in corrections)

    assert question.type == "true_false"
    assert question.standard_answer == "true"
    assert "options" not in question.content_json


@pytest.mark.asyncio
@pytest.mark.parametrize("dialogue_required", [False, True])
async def test_generation_retries_wrong_presentation_and_persists(seeded, monkeypatch, dialogue_required):
    from tests.test_question_dialogue_units import DIALOGUE

    user_id, kp_id, _, _ = seeded
    _patch_common(monkeypatch)
    monkeypatch.setattr(question_generator.get_settings(), "question_dialogue_ratio", float(dialogue_required))
    payload = json.loads(_TF_FINAL_JSON)
    payload["content"]["dialogue"] = DIALOGUE
    dialogue_json = json.dumps(payload)
    responses = [_TF_FINAL_JSON, dialogue_json] if dialogue_required else [dialogue_json, _TF_FINAL_JSON]
    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(side_effect=[_mock_response(content=text) for text in responses])
    _patch_agent_resolver(monkeypatch, mock_client)
    async with async_session_factory() as db:
        question = await question_generator.generate_question(db, kp_id, user_id)
        await db.commit()
    assert mock_client.chat.completions.create.call_count == 2
    assert (question.content_json.get("dialogue") is not None) == dialogue_required
    assert question.type == "true_false"
    assert question.standard_answer == "true"
    prompt = mock_client.chat.completions.create.call_args_list[0].kwargs["messages"][0]["content"]
    assert ("Required presentation: dialogue analysis" in prompt) == dialogue_required


@pytest.mark.asyncio
async def test_true_false_agent_unparseable_answer_raises(seeded, monkeypatch):
    """Agent 路径: 答案既非 true/false 也无法规范化 -> completion_check 驳回 (schema 层拦截)。"""
    _user_id, _kp_plain_id, kp_refs_id, plan_id = seeded
    _patch_common(monkeypatch)
    bad_tf = json.dumps(
        {"content": {"stem": "气的数量不限。", "correct_answer": "maybe"}, "standard_answer": "maybe"},
        ensure_ascii=False,
    )
    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(
        side_effect=[_mock_response(content=bad_tf), _mock_response(content=_TF_FINAL_JSON)]
    )
    _patch_agent_resolver(monkeypatch, mock_client)

    async with async_session_factory() as db:
        plan = (await db.execute(select(Plan).where(Plan.id == plan_id))).scalar_one()
        question = await question_generator.generate_question(db, kp_refs_id, plan.user_id, plan.question_strategy)
        await db.commit()

    assert mock_client.chat.completions.create.call_count == 2
    assert question.standard_answer == "true"
