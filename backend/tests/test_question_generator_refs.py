"""出题统一 Agent 路径 (question_generator) 的 DB 级测试。

模型调用全部 mock (不跑真实 AI): 有无参考链接均走 AgentRunner，
提供 web_search/web_fetch 双工具和平台搜索，completion_check 校验题目 JSON。
种子走 ORM, 命名带唯一 tag, setup/teardown 清理。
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
from app.schemas.question import GeneratedQuestion
from app.services import agent_activity, question_generator, web_tools
from app.services.ai_call import AIResponseError
from app.services.model_resolver import ResolvedAICall
from sqlalchemy import delete, select

_TAG = "qgen-refs-test"

_FINAL_JSON = json.dumps(
    {
        "explanation": "结合题设条件与知识点说明正确解法。",
        "type": "choice_single",
        "content": {
            "stem": "关于气的说法, 正确的是?",
            "options": [
                {"label": "A", "text": "气是棋子本身"},
                {"label": "B", "text": "气是棋子紧邻的空交叉点"},
                {"label": "C", "text": "气只有 diagonals"},
                {"label": "D", "text": "气与提子无关"},
            ],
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
    """alice + 自由输入大纲 + 带参考链接的 KP + plan。返回 (user_id, kp_id, plan_id, outline_id)。"""
    await _purge()
    async with async_session_factory() as db:
        alice = (await db.execute(select(User).where(User.username == "alice"))).scalar_one()
        outline = Outline(id=uuid4(), user_id=alice.id, domain=_TAG, depth_type="fundamental")
        db.add(outline)
        await db.flush()
        kp = KnowledgePoint(
            id=uuid4(),
            outline_id=outline.id,
            chapter_index=0,
            title="气与提子",
            description="气的概念",
            order_index=0,
            reference_links=[{"url": "https://weiqi.example.com/joseki", "note": "定式变化谱, 出题核对用"}],
        )
        plan = Plan(outline_id=outline.id, user_id=alice.id, daily_minutes=30)
        db.add_all([kp, plan])
        await db.commit()
        yield alice.id, kp.id, plan.id, outline.id
    await _purge()


def _patch_common(monkeypatch):
    """embedding / 解析后台任务 / MCP 传输层统一 mock。"""
    monkeypatch.setattr(question_generator.get_settings(), "question_dialogue_ratio", 0.0)
    monkeypatch.setattr(question_generator, "_previous_question_variant", AsyncMock(return_value=None))
    monkeypatch.setattr(
        question_generator,
        "resolve_and_call_ai_embedding",
        AsyncMock(return_value=[0.0] * 2048),
    )
    monkeypatch.setattr(question_generator, "_select_question_type", AsyncMock(return_value="choice_single"))
    # 题型按比例随机混入: 本文件全部用例钉死单选, 判断题路径见 test_true_false_generation.py

    async def fake_mcp(endpoint_url, tool_name, args, timeout):
        if tool_name == "search_pro":
            return json.dumps(
                {
                    "pages": [
                        {
                            "title": "MOCK 搜索结果",
                            "url": "https://search.example.com/hit",
                            "snippet": "mock snippet",
                        }
                    ]
                },
                ensure_ascii=False,
            )
        assert tool_name == "web_fetch"
        return f"MOCK_PAGE_CONTENT of {args['url']}"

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


def _mock_tool_call(call_id, func_name, func_args):
    tc = MagicMock()
    tc.id = call_id
    tc.function = MagicMock()
    tc.function.name = func_name
    tc.function.arguments = json.dumps(func_args) if isinstance(func_args, dict) else func_args
    return tc


def _patch_agent_resolver(monkeypatch, mock_client, spy):
    async def fake_resolve(db, user_id, function_point, temperature):
        spy["called"] = True
        assert function_point == "question_generation"
        return ResolvedAICall(client=mock_client, model="fake-model", temperature=temperature, enable_thinking=False)

    monkeypatch.setattr(question_generator, "resolve_ai_call", fake_resolve)


@pytest.mark.asyncio
async def test_no_refs_uses_agent_with_search_and_fetch_tools(seeded, monkeypatch):
    """无参考链接也提供 MCP 工具与平台搜索，prompt 不注入 refs 块。"""
    _user_id, kp_id, plan_id, _ = seeded
    async with async_session_factory() as db:
        kp = (await db.execute(select(KnowledgePoint).where(KnowledgePoint.id == kp_id))).scalar_one()
        kp.reference_links = None
        await db.commit()

    _patch_common(monkeypatch)
    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(return_value=_mock_response(content=_FINAL_JSON))
    agent_spy = {}
    _patch_agent_resolver(monkeypatch, mock_client, agent_spy)

    async with async_session_factory() as db:
        plan = (await db.execute(select(Plan).where(Plan.id == plan_id))).scalar_one()
        question = await question_generator.generate_question(db, kp_id, plan.user_id, plan.question_strategy)
        await db.commit()

    assert agent_spy["called"] is True
    kwargs = mock_client.chat.completions.create.call_args.kwargs
    assert {t["function"]["name"] for t in kwargs["tools"]} == {"web_search", "web_fetch"}
    assert kwargs["extra_body"]["enable_search"] is False
    prompt = kwargs["messages"][0]["content"]
    assert "<reference_links>" not in prompt
    assert "<question_requirements>" not in prompt
    assert question.content_json["stem"] == "关于气的说法, 正确的是?"


@pytest.mark.asyncio
@pytest.mark.parametrize("rejected_draft", ["{}", "题目内容暂缺"])
async def test_undeliverable_correction_switches_type_without_replanning_or_saving_twice(
    seeded, monkeypatch, rejected_draft
):
    user_id, kp_id, _, _ = seeded
    _patch_common(monkeypatch)
    planner = AsyncMock(return_value="locate_correct")
    monkeypatch.setattr(question_generator, "_select_question_type", planner)
    client = MagicMock()
    author = AsyncMock(side_effect=[_mock_response(content=rejected_draft), _mock_response(content=_FINAL_JSON)])
    client.chat.completions.create = author
    _patch_agent_resolver(monkeypatch, client, {})

    async with async_session_factory() as db:
        question = await question_generator.generate_question(db, kp_id, user_id)
        assert (await db.scalars(select(Question).where(Question.kp_id == kp_id))).all() == [question]
        assert question.type == "choice_single"
    planner.assert_awaited_once()
    attempt, replacement = author.await_args_list
    original_prompt = attempt.kwargs["messages"][0]["content"]
    replacement_prompt = replacement.kwargs["messages"][0]["content"]
    assert original_prompt.split("\nAllowed types:")[0] == replacement_prompt.split("\nAllowed types:")[0]
    assert 'Allowed types: ["locate_correct"]' in original_prompt
    assert 'Allowed types: ["choice_single"]' in replacement_prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("prefix", ["", "答案为B。"])
async def test_correction_fallback_keeps_choice_letters_cited_by_the_explanation(seeded, monkeypatch, prefix):
    user_id, kp_id, _, _ = seeded
    _patch_common(monkeypatch)
    monkeypatch.setattr(question_generator, "_select_question_type", AsyncMock(return_value="locate_correct"))
    shuffle = MagicMock()
    monkeypatch.setattr(question_generator, "_shuffle_choice_options", shuffle)
    choices = [
        {"label": "A", "text": "写在 ON 和写在 WHERE 效果相同。"},
        {"label": "B", "text": "写在 ON 中会保留未匹配的员工，写在 WHERE 中会过滤他们。"},
        {"label": "C", "text": "写在 WHERE 中会保留未匹配的员工，写在 ON 中会过滤他们。"},
        {"label": "D", "text": "ON 只作用于左表，WHERE 只作用于右表。"},
    ]
    explanation = (
        prefix + "因此 B 正确，C 说反了，A 忽略了 NULL 在 WHERE 中被过滤的影响，D 对 ON/WHERE 作用对象的描述是错误的。"
    )
    fallback = {
        "type": "choice_single",
        "content": {"stem": "员工 LEFT JOIN 部门时，右表条件写在哪里会保留未匹配的员工？", "options": choices},
        "standard_answer": "B",
        "explanation": explanation,
    }
    client = MagicMock()
    client.chat.completions.create = AsyncMock(
        side_effect=[_mock_response(content="{}"), _mock_response(content=json.dumps(fallback))]
    )
    _patch_agent_resolver(monkeypatch, client, {})
    async with async_session_factory() as db:
        question = await question_generator.generate_question(db, kp_id, user_id)
        assert question.content_json["options"] == choices
        assert question.standard_answer == "B"
        assert question.explanation == explanation
    assert client.chat.completions.create.await_count == 2
    shuffle.assert_not_called()


@pytest.mark.asyncio
async def test_question_prompt_injects_enriched_depth_context(seeded, monkeypatch):
    """出题 prompt 注入所选深度档位的富化文本; 无档位缓存的 outline 回退裸 slug。"""
    _user_id, kp_id, plan_id, outline_id = seeded
    async with async_session_factory() as db:
        kp = (await db.execute(select(KnowledgePoint).where(KnowledgePoint.id == kp_id))).scalar_one()
        kp.reference_links = None
        outline = (await db.execute(select(Outline).where(Outline.id == outline_id))).scalar_one()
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

    _patch_common(monkeypatch)
    agent_call = AsyncMock(
        return_value=GeneratedQuestion.model_validate(json.loads(_FINAL_JSON)),
    )
    monkeypatch.setattr(question_generator, "_run_question_agent", agent_call)

    async with async_session_factory() as db:
        plan = (await db.execute(select(Plan).where(Plan.id == plan_id))).scalar_one()
        await question_generator.generate_question(db, kp_id, plan.user_id, plan.question_strategy)
        await db.commit()

    prompt = agent_call.call_args.args[2]
    assert "「考点速通」(exam_sprint): 只背高频考点, 预计学习时长 2-3 周" in prompt

    # 无缓存(存量形状)→ 裸 slug 注入, 与旧行为零回归
    async with async_session_factory() as db:
        outline = (await db.execute(select(Outline).where(Outline.id == outline_id))).scalar_one()
        outline.depth_type = "fundamental"
        outline.depth_options_json = None
        await db.commit()
    agent_call.reset_mock()
    async with async_session_factory() as db:
        plan = (await db.execute(select(Plan).where(Plan.id == plan_id))).scalar_one()
        await question_generator.generate_question(db, kp_id, plan.user_id, plan.question_strategy)
        await db.commit()
    prompt = agent_call.call_args.args[2]
    assert "at this depth level: fundamental" in prompt


@pytest.mark.asyncio
async def test_requirements_block_injected_into_prompt(seeded, monkeypatch):
    """快照行带出题要求 -> prompt 渲染 <question_requirements> 块。

    无参考链接的知识点也会注入出题要求。
    """
    user_id, kp_id, plan_id, _ = seeded
    async with async_session_factory() as db:
        kp = (await db.execute(select(KnowledgePoint).where(KnowledgePoint.id == kp_id))).scalar_one()
        kp.reference_links = None
        db.add(
            KpLearningSnapshot(
                id=uuid4(),
                user_id=user_id,
                kp_id=kp_id,
                summary_status="ready",
                summary="旧快照",
                question_requirements=["多出计算题", "题干用零售场景"],
            )
        )
        await db.commit()

    _patch_common(monkeypatch)
    agent_call = AsyncMock(
        return_value=GeneratedQuestion.model_validate(json.loads(_FINAL_JSON)),
    )
    monkeypatch.setattr(question_generator, "_run_question_agent", agent_call)

    async with async_session_factory() as db:
        plan = (await db.execute(select(Plan).where(Plan.id == plan_id))).scalar_one()
        await question_generator.generate_question(db, kp_id, plan.user_id, plan.question_strategy)
        await db.commit()

    prompt = agent_call.call_args.args[2]
    assert "<question_requirements>" in prompt
    assert "- 多出计算题" in prompt
    assert "- 题干用零售场景" in prompt
    assert "Honor EVERY item" in prompt
    # 快照正文照常注入 (同一条快照行的两个消费面互不影响)
    assert "<kp_learning_snapshot>" in prompt


@pytest.mark.asyncio
async def test_refs_uses_agent_with_search_and_fetch_tools(seeded, monkeypatch):
    """有参考链接: AgentRunner 路径, 工具面为 web_search/web_fetch 双工具, prompt 注入 refs 块, 工具结果回喂模型。"""
    _user_id, kp_id, plan_id, _ = seeded
    _patch_common(monkeypatch)
    agent_spy: dict = {"called": False}
    mock_client = MagicMock()
    resp_tool = _mock_response(
        tool_calls=[_mock_tool_call("tc1", "web_fetch", {"url": "https://weiqi.example.com/joseki"})]
    )
    resp_final = _mock_response(content=_FINAL_JSON)
    mock_client.chat.completions.create = AsyncMock(side_effect=[resp_tool, resp_final])
    _patch_agent_resolver(monkeypatch, mock_client, agent_spy)

    async with async_session_factory() as db:
        plan = (await db.execute(select(Plan).where(Plan.id == plan_id))).scalar_one()
        question = await question_generator.generate_question(db, kp_id, plan.user_id, plan.question_strategy)
        await db.commit()

    assert agent_spy["called"] is True
    assert mock_client.chat.completions.create.call_count == 2

    first_kwargs = mock_client.chat.completions.create.call_args_list[0][1]
    tool_names = {t["function"]["name"] for t in first_kwargs["tools"]}
    assert tool_names == {"web_search", "web_fetch"}
    assert first_kwargs["extra_body"]["enable_search"] is False
    system_prompt = first_kwargs["messages"][0]["content"]
    assert "<reference_links>" in system_prompt
    assert "https://weiqi.example.com/joseki — 定式变化谱, 出题核对用" in system_prompt

    second_kwargs = mock_client.chat.completions.create.call_args_list[1][1]
    tool_msgs = [m for m in second_kwargs["messages"] if m.get("role") == "tool"]
    assert len(tool_msgs) == 1
    assert tool_msgs[0]["tool_call_id"] == "tc1"
    assert "MOCK_PAGE_CONTENT of https://weiqi.example.com/joseki" in tool_msgs[0]["content"]

    assert "correct_answer" not in question.content_json
    assert next(o for o in question.content_json["options"] if o["label"] == question.standard_answer)["text"] == (
        "气是棋子紧邻的空交叉点"
    )


@pytest.mark.asyncio
async def test_refs_search_round_trip(seeded, monkeypatch):
    """web_search 往返: 搜索结果以 tool 消息回喂模型, 后续 fetch + 作答正常落库。"""
    _user_id, kp_id, plan_id, _ = seeded
    _patch_common(monkeypatch)
    mock_client = MagicMock()
    resp_search = _mock_response(tool_calls=[_mock_tool_call("tc-s", "web_search", {"query": "围棋定式变化"})])
    resp_fetch = _mock_response(
        tool_calls=[_mock_tool_call("tc-f", "web_fetch", {"url": "https://weiqi.example.com/joseki"})]
    )
    resp_final = _mock_response(content=_FINAL_JSON)
    mock_client.chat.completions.create = AsyncMock(side_effect=[resp_search, resp_fetch, resp_final])
    _patch_agent_resolver(monkeypatch, mock_client, {})

    async with async_session_factory() as db:
        plan = (await db.execute(select(Plan).where(Plan.id == plan_id))).scalar_one()
        question = await question_generator.generate_question(db, kp_id, plan.user_id, plan.question_strategy)
        await db.commit()

    assert mock_client.chat.completions.create.call_count == 3
    third_kwargs = mock_client.chat.completions.create.call_args_list[2][1]
    tool_msgs = [m for m in third_kwargs["messages"] if m.get("role") == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["tc-s", "tc-f"]
    # search_pro 原始 JSON 经 _format_search_results 渲染为编号列表
    assert "MOCK 搜索结果" in tool_msgs[0]["content"]
    assert "https://search.example.com/hit" in tool_msgs[0]["content"]
    assert "MOCK_PAGE_CONTENT of https://weiqi.example.com/joseki" in tool_msgs[1]["content"]
    assert (
        next(o for o in question.content_json["options"] if o["label"] == question.standard_answer)["text"]
        == "气是棋子紧邻的空交叉点"
    )


@pytest.mark.asyncio
async def test_refs_invalid_json_rejected_then_accepted(seeded, monkeypatch):
    """非 JSON 收尾被 completion_check 驳回, 缺陷回注后第二次解析成功。"""
    _user_id, kp_id, plan_id, _ = seeded
    _patch_common(monkeypatch)
    mock_client = MagicMock()
    resp_bad = _mock_response(content="我觉得这道题应该考打劫。")
    resp_final = _mock_response(content=_FINAL_JSON)
    mock_client.chat.completions.create = AsyncMock(side_effect=[resp_bad, resp_final])
    _patch_agent_resolver(monkeypatch, mock_client, {})

    async with async_session_factory() as db:
        plan = (await db.execute(select(Plan).where(Plan.id == plan_id))).scalar_one()
        question = await question_generator.generate_question(db, kp_id, plan.user_id, plan.question_strategy)
        await db.commit()

    assert mock_client.chat.completions.create.call_count == 2
    second_kwargs = mock_client.chat.completions.create.call_args_list[1][1]
    correction = [m for m in second_kwargs["messages"] if m.get("role") == "user"]
    assert any("must be a single JSON object" in m["content"] for m in correction)
    assert all("没有通过工具提交的内容不计入产物" not in m["content"] for m in correction)
    assert question.content_json["stem"] == "关于气的说法, 正确的是?"


@pytest.mark.asyncio
async def test_refs_agent_exhaustion_maps_to_ai_response_error(seeded, monkeypatch):
    """模型一直调工具耗尽迭代 -> AgentError -> AIResponseError (502 语义)。"""
    _user_id, kp_id, plan_id, _ = seeded
    _patch_common(monkeypatch)
    mock_client = MagicMock()

    def always_tool(*args, **kwargs):
        return _mock_response(
            tool_calls=[_mock_tool_call(f"tc-{uuid4()}", "web_fetch", {"url": "https://a.example.com"})]
        )

    mock_client.chat.completions.create = AsyncMock(side_effect=always_tool)
    _patch_agent_resolver(monkeypatch, mock_client, {})

    async with async_session_factory() as db:
        plan = (await db.execute(select(Plan).where(Plan.id == plan_id))).scalar_one()
        with pytest.raises(AIResponseError):
            await question_generator.generate_question(db, kp_id, plan.user_id, plan.question_strategy)


@pytest.mark.asyncio
async def test_refs_activity_registered_during_tool_and_cleared_after(seeded, monkeypatch):
    """activity_key 透传: 工具执行期间注册表可查到活动, 回合结束后清理干净。"""
    _user_id, kp_id, plan_id, _ = seeded
    _patch_common(monkeypatch)

    act_key = f"question:{uuid4()}"
    seen_during_tool: list[str | None] = []

    async def spy_mcp(endpoint_url, tool_name, args, timeout):
        # _tracked 包装器在 handler 执行前已 mark_tool_start
        seen_during_tool.append(agent_activity.get_activity(act_key))
        assert tool_name == "web_fetch"
        return f"MOCK_PAGE_CONTENT of {args['url']}"

    monkeypatch.setattr(web_tools, "_mcp_call", spy_mcp)

    mock_client = MagicMock()
    resp_tool = _mock_response(
        tool_calls=[_mock_tool_call("tc1", "web_fetch", {"url": "https://weiqi.example.com/joseki"})]
    )
    resp_final = _mock_response(content=_FINAL_JSON)
    mock_client.chat.completions.create = AsyncMock(side_effect=[resp_tool, resp_final])
    _patch_agent_resolver(monkeypatch, mock_client, {})

    async with async_session_factory() as db:
        plan = (await db.execute(select(Plan).where(Plan.id == plan_id))).scalar_one()
        await question_generator.generate_question(
            db, kp_id, plan.user_id, plan.question_strategy, activity_key=act_key
        )
        await db.commit()

    assert seen_during_tool == ["web_fetch"]
    assert agent_activity.get_activity(act_key) is None


@pytest.mark.asyncio
async def test_refs_activity_cleared_on_agent_error(seeded, monkeypatch):
    """Agent 失败路径 (迭代耗尽 -> AIResponseError): finally 兜底清理注册表残留。"""
    _user_id, kp_id, plan_id, _ = seeded
    _patch_common(monkeypatch)

    act_key = f"question:{uuid4()}"

    async def leaky_mcp(endpoint_url, tool_name, args, timeout):
        # 工具执行中登记另一工具名: 本工具的 mark_tool_end 不会清除它,
        # 只有回合结束的 finally clear_activity 兜底能清 (模拟异常残留)
        agent_activity.mark_tool_start(act_key, "web_search")
        return "MOCK"

    monkeypatch.setattr(web_tools, "_mcp_call", leaky_mcp)

    mock_client = MagicMock()

    def always_tool(*args, **kwargs):
        return _mock_response(
            tool_calls=[_mock_tool_call(f"tc-{uuid4()}", "web_fetch", {"url": "https://a.example.com"})]
        )

    mock_client.chat.completions.create = AsyncMock(side_effect=always_tool)
    _patch_agent_resolver(monkeypatch, mock_client, {})

    async with async_session_factory() as db:
        plan = (await db.execute(select(Plan).where(Plan.id == plan_id))).scalar_one()
        with pytest.raises(AIResponseError):
            await question_generator.generate_question(
                db, kp_id, plan.user_id, plan.question_strategy, activity_key=act_key
            )

    assert agent_activity.get_activity(act_key) is None


@pytest.mark.asyncio
async def test_research_budget_reserves_final_generation_and_repair_rounds(seeded, monkeypatch):
    user_id, kp_id, _, _ = seeded
    _patch_common(monkeypatch)
    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(
        side_effect=[
            *[
                _mock_response(tool_calls=[_mock_tool_call(f"search-{i}", "web_search", {"query": "气与提子"})])
                for i in range(3)
            ],
            _mock_response(content=_FINAL_JSON),
        ]
    )
    _patch_agent_resolver(monkeypatch, mock_client, {})
    async with async_session_factory() as db:
        question = await question_generator.generate_question(db, kp_id, user_id)
        assert question.type == "choice_single"
        await db.commit()
    calls = mock_client.chat.completions.create.call_args_list
    assert len(calls) == 4
    assert calls[-1].kwargs.get("tools", []) == []
    assert calls[-1].kwargs["extra_body"]["enable_search"] is False
    assert all(call.kwargs["response_format"]["type"] == "json_schema" for call in calls)
    assert all(call.kwargs["response_format"]["json_schema"]["strict"] for call in calls)
    assert any("Research budget" in str(message.get("content", "")) for message in calls[-1].kwargs["messages"])
