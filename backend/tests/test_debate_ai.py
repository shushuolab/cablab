"""AI 契约：显式嵌套 Schema、真实来源约束与工具提交产物。"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
from app.schemas.debate import DebateJudgment, DebateSource, DebateVerification
from app.services import debate_ai
from app.services.agent_runner import AgentResult
from openai import AsyncOpenAI
from pydantic import BaseModel

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def no_database_materials(monkeypatch):
    from app.services import material_grounding

    monkeypatch.setattr(material_grounding, "load_context", AsyncMock(return_value=None))
    monkeypatch.setattr(material_grounding, "review_output", AsyncMock(return_value=[]))


@pytest.mark.parametrize("fetch_name", ["web_fetch", "FETCH_URL", "ReadWebPage"])
async def test_judge_web_fetch_name_matches_sdk_request_and_mcp(monkeypatch, fetch_name):
    from app.services import web_tools

    requests = []
    mcp_calls = []
    source = {"url": "https://example.com/source", "title": "资料", "fact": "已核验事实"}

    def respond(request):
        requests.append(json.loads(request.content))
        name, arguments = (
            (fetch_name, {"url": source["url"]})
            if len(requests) == 1
            else (
                "submit_judgment",
                {
                    "impact": 2,
                    "reason": "已核实论据",
                    "verification": {"verdict": "supported", "findings": "有来源支持", "sources": [source]},
                },
            )
        )
        return httpx.Response(
            200,
            json={
                "id": f"completion-{len(requests)}",
                "object": "chat.completion",
                "created": 0,
                "model": "test-model",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": f"call-{len(requests)}",
                                    "type": "function",
                                    "function": {"name": name, "arguments": json.dumps(arguments)},
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
            },
        )

    async def mcp_call(endpoint, name, arguments, timeout):
        mcp_calls.append((endpoint, name, arguments))
        return "已核验事实的网页正文"

    monkeypatch.setattr(web_tools, "_mcp_call", mcp_call)
    monkeypatch.setattr(
        debate_ai,
        "get_settings",
        lambda: SimpleNamespace(debate_judge_web_calls=1, debate_judge_timeout=10, debate_judge_iterations=4),
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http_client:
        client = AsyncOpenAI(api_key="offline-test", base_url="https://test.invalid/v1", http_client=http_client)

        async def resolve(**_kwargs):
            return SimpleNamespace(
                client=client, model="test-model", enable_thinking=False, temperature=0.4, user_profile_block=""
            )

        monkeypatch.setattr(debate_ai, "resolve_ai_call", resolve)
        result = await debate_ai.judge(None, uuid4(), {"recent_messages": []})

    assert (
        result.impact == 2
        and result.verification.verdict == "supported"
        and result.verification.sources[0].url == source["url"]
    )
    assert len(requests) == 2
    assert [tool["function"]["name"] for tool in requests[0]["tools"]] == [
        "web_search",
        "web_fetch",
        "submit_judgment",
    ]
    # One fetch consumes the shared research budget; the next model request can only submit.
    assert [tool["function"]["name"] for tool in requests[1]["tools"]] == ["submit_judgment"]
    assert mcp_calls == [(web_tools._MCP_FETCH_URL, "web_fetch", {"url": source["url"]})]
    assert "fetch_url" not in json.dumps(requests)


@pytest.fixture(autouse=True)
def approve_speech_unless_test_overrides(monkeypatch):
    from app.schemas.debate import DebateSpeechReview

    async def review(*_args):
        return DebateSpeechReview(draft_conclusion="Assigned position", stance_consistent=True, issues=[])

    monkeypatch.setattr(debate_ai, "review_speech", review)


async def test_judge_can_submit_immediately_without_research_and_uses_own_model(monkeypatch):
    captured = {}

    async def resolve(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            client=None,
            model="judge-model",
            enable_thinking=False,
            temperature=kwargs["temperature"],
            user_profile_block="private learner profile",
        )

    class Runner:
        def __init__(self, **kwargs):
            assert kwargs["model"] == "judge-model"
            assert kwargs["user_profile_block"] == "" and not kwargs["enable_search"]
            self.handlers = {}

        def register_tool(self, name, description, schema, handler):
            self.handlers[name] = handler
            if name == "submit_judgment":
                contract = schema.model_json_schema()
                assert "verification" in contract["properties"] and "$defs" in contract
                assert not {"ledger", "verify_claims", "history_message_ids"} & contract["properties"].keys()
                assert contract["additionalProperties"] is False

        async def run(self, **kwargs):
            assert set(self.handlers) == {"web_search", "web_fetch", "submit_judgment"}
            assert kwargs["temperature"] < 0.2 and await kwargs["completion_check"]("")
            await self.handlers["submit_judgment"](DebateJudgment(impact=1, reason="有效回应质疑"))
            assert kwargs["stop_when"]()
            assert await kwargs["completion_check"]("") is None
            return AgentResult(iterations=1)

    monkeypatch.setattr(debate_ai, "resolve_ai_call", resolve)
    monkeypatch.setattr(debate_ai, "AgentRunner", Runner)
    result = await debate_ai.judge(None, uuid4(), {"recent_messages": []})
    assert result.impact == 1 and result.verification is None
    assert captured["function_point"] == "debate_judge"


@pytest.mark.parametrize("read_source", [True, False])
async def test_exhausted_judge_finishes_without_tools_and_preserves_tool_history(monkeypatch, read_source):
    from app.services import web_tools

    requests = []
    source = {"url": "https://example.com/evidence", "title": "资料", "fact": "网页已确认的事实"}

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) <= 2:
            tool = "web_fetch" if read_source else "web_search"
            args = {"url": source["url"]} if read_source else {"query": "待核验主张"}
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": f"call-{len(requests)}",
                        "type": "function",
                        "function": {"name": tool, "arguments": json.dumps(args)},
                    }
                ],
            }
        else:
            corrected = not read_source and len(requests) == 4
            message = {
                "role": "assistant",
                "content": json.dumps(
                    {
                        "impact": 1 if corrected else 2,
                        "reason": "根据可靠论证评分",
                        "verification": {
                            "verdict": "uncertain" if corrected else "supported",
                            "findings": "证据不足" if corrected else "核验结论",
                            "sources": [] if corrected else [source],
                        },
                    }
                ),
            }
        return httpx.Response(
            200,
            json={
                "id": f"completion-{len(requests)}",
                "object": "chat.completion",
                "created": 0,
                "model": "test-model",
                "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
            },
        )

    async def mcp_call(*_args):
        return "完整网页证据：事实需要版本条件。" if read_source else "搜索摘要不等于已读取网页。"

    monkeypatch.setattr(web_tools, "_mcp_call", mcp_call)
    monkeypatch.setattr(
        debate_ai,
        "get_settings",
        lambda: SimpleNamespace(debate_judge_web_calls=3, debate_judge_timeout=10, debate_judge_iterations=2),
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http_client:
        client = AsyncOpenAI(api_key="offline-test", base_url="https://test.invalid/v1", http_client=http_client)

        async def resolve(**_kwargs):
            return SimpleNamespace(
                client=client, model="test-model", enable_thinking=False, temperature=0.4, user_profile_block=""
            )

        monkeypatch.setattr(debate_ai, "resolve_ai_call", resolve)
        if read_source:
            result = await debate_ai.judge(None, uuid4(), {"recent_messages": []})
            assert (
                result.impact == 2
                and result.verification.verdict == "supported"
                and result.verification.sources[0].url == source["url"]
            )
        else:
            result = await debate_ai.judge(None, uuid4(), {"recent_messages": []})
            assert result.impact == 1 and result.verification.verdict == "uncertain"
            assert not result.verification.sources
            assert "Judgment rejected" in requests[-1]["messages"][-1]["content"]

    assert len(requests) == (3 if read_source else 4)
    assert all("tools" not in r and "tool_choice" not in r and not r.get("enable_search", False) for r in requests[2:])
    final = requests[-1]
    history = final["messages"]
    assert history[1:4] == requests[1]["messages"][1:4]
    assert [m["tool_call_id"] for m in history if m["role"] == "tool"] == ["call-1", "call-2"]
    assert [m for m in history if m["role"] == "tool"][-1]["content"] == await mcp_call()


@pytest.mark.parametrize(
    "invalid", [None, "impact", "foreign_message", "old_query", "unsupported_fact", "persistent_invalid"]
)
async def test_judge_sdk_submission_and_correction_with_zero_web_budget(monkeypatch, invalid):
    requests = []
    message_id = str(uuid4())
    valid = {"impact": 1, "reason": "回应了关键质疑", "evidence_message_ids": [message_id]}

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        result = dict(valid)
        if len(requests) == 1 or invalid == "persistent_invalid":
            if invalid in {"impact", "persistent_invalid"}:
                result["impact"] = 4
            elif invalid == "foreign_message":
                result["evidence_message_ids"] = [str(uuid4())]
            elif invalid == "old_query":
                result["history_message_ids"] = [message_id]
            elif invalid == "unsupported_fact":
                result["verification"] = {"verdict": "supported", "findings": "没有来源", "sources": []}
        if invalid == "persistent_invalid" and "tools" not in body:
            return httpx.Response(
                200,
                json={
                    "id": "final",
                    "object": "chat.completion",
                    "created": 0,
                    "model": "judge-model",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": json.dumps(valid)}}],
                },
            )
        return httpx.Response(
            200,
            json={
                "id": "completion",
                "object": "chat.completion",
                "created": 0,
                "model": "judge-model",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": f"call-{len(requests)}",
                                    "type": "function",
                                    "function": {"name": "submit_judgment", "arguments": json.dumps(result)},
                                }
                            ],
                        },
                    }
                ],
            },
        )

    monkeypatch.setattr(
        debate_ai,
        "get_settings",
        lambda: SimpleNamespace(debate_judge_web_calls=0, debate_judge_timeout=10, debate_judge_iterations=4),
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http_client:
        client = AsyncOpenAI(api_key="offline-test", base_url="https://test.invalid/v1", http_client=http_client)

        async def resolve(**kwargs):
            assert kwargs["function_point"] == "debate_judge" and kwargs["temperature"] == 0.15
            return SimpleNamespace(
                client=client,
                model="judge-model",
                enable_thinking=False,
                temperature=0.15,
                user_profile_block="private profile",
            )

        monkeypatch.setattr(debate_ai, "resolve_ai_call", resolve)
        result = await debate_ai.judge(
            None,
            uuid4(),
            {
                "current_message_id": message_id,
                "recent_messages": [{"id": message_id, "sequence": 1, "side": "pro", "content": "论证"}],
            },
        )

    assert result.impact == 1 and result.evidence_message_ids == [UUID(message_id)]
    if invalid == "persistent_invalid":
        assert len(requests) == 5 and "tools" not in requests[-1]
        assert "Only these URLs were successfully read" in requests[-1]["messages"][-1]["content"]
    else:
        assert len(requests) == (2 if invalid else 1)
    assert all([t["function"]["name"] for t in r["tools"]] == ["submit_judgment"] for r in requests if "tools" in r)
    assert all(not r.get("enable_search", False) and r["temperature"] == 0.15 for r in requests)
    assert "private profile" not in json.dumps(requests)
    if invalid and invalid != "persistent_invalid":
        assert requests[-1]["messages"][-1]["role"] == "tool"
        assert requests[-1]["messages"][-1]["tool_call_id"] == "call-1"


async def test_judge_timeout_finishes_with_completed_research_and_full_context(monkeypatch):
    from app.services import web_tools
    from app.services.web_tools import WebFetchParams

    source = DebateSource(url="https://example.com/read", title="资料", fact="可靠事实")
    context = {"recent_messages": [{"id": str(uuid4()), "sequence": 1, "side": "pro", "content": "论证"}]}

    async def resolve(**kwargs):
        return SimpleNamespace(
            client=None, model="test", enable_thinking=False, temperature=0.15, user_profile_block=""
        )

    class Runner:
        def __init__(self, **kwargs):
            self.handlers = {}

        def register_tool(self, name, description, schema, handler):
            self.handlers[name] = handler

        async def run(self, **kwargs):
            await self.handlers["web_fetch"](WebFetchParams(url=source.url))
            raise TimeoutError("研究超时")

    async def fetch(*args, **kwargs):
        return "已经读取的完整证据"

    async def conclude(**kwargs):
        assert not kwargs["enable_search"] and "tools" not in kwargs
        supplied = json.loads(kwargs["messages"][1]["content"])
        assert supplied["recent_messages"] == context["recent_messages"]
        assert supplied["research_results"][0]["result"] == "已经读取的完整证据"
        return DebateJudgment(
            impact=1,
            reason="保留可靠论证",
            verification=DebateVerification(verdict="supported", findings="有来源支持", sources=[source]),
        )

    monkeypatch.setattr(debate_ai, "resolve_ai_call", resolve)
    monkeypatch.setattr(debate_ai, "AgentRunner", Runner)
    monkeypatch.setattr(debate_ai, "call_ai_json", conclude)
    monkeypatch.setattr(web_tools, "web_fetch", fetch)
    result = await debate_ai.judge(None, uuid4(), context)
    assert result.impact == 1 and result.verification.sources == [source]


async def test_judge_rejects_unread_or_failed_sources(monkeypatch):
    async def resolve(**kwargs):
        return SimpleNamespace(client=None, model="test", enable_thinking=False, temperature=0.4, user_profile_block="")

    class Url(BaseModel):
        url: str

    def web_tools(runner, *, register_fn, **kwargs):
        async def fetch(_args):
            return "联网工具调用失败: 模拟网络故障"

        register_fn("web_fetch", "fetch", Url, fetch)

    class Runner:
        def __init__(self, **kwargs):
            self.handlers = {}

        def register_tool(self, name, description, schema, handler):
            self.handlers[name] = handler

        async def run(self, **kwargs):
            source = DebateSource(url="https://example.com/source", title="资料", fact="未经核实")
            unsupported = DebateJudgment(
                impact=2,
                reason="待核实",
                verification=DebateVerification(verdict="supported", findings="支持", sources=[source]),
            )
            with pytest.raises(ValueError, match="actually read"):
                await self.handlers["submit_judgment"](unsupported)
            await self.handlers["web_fetch"](Url(url=source.url))
            with pytest.raises(ValueError, match="actually read"):
                await self.handlers["submit_judgment"](unsupported)
            await self.handlers["submit_judgment"](
                DebateJudgment(
                    impact=0,
                    reason="无法核实",
                    verification=DebateVerification(verdict="uncertain", findings="无法核实"),
                )
            )
            return AgentResult(iterations=3)

    monkeypatch.setattr(debate_ai, "resolve_ai_call", resolve)
    monkeypatch.setattr(debate_ai, "AgentRunner", Runner)
    monkeypatch.setattr(debate_ai, "register_web_tools", web_tools)
    result = await debate_ai.judge(None, uuid4(), {"recent_messages": []})
    assert result.verification.verdict == "uncertain" and not result.verification.sources


@pytest.mark.parametrize("level,rank", [("beginner", 1), ("standard", 2), ("expert", 3)])
async def test_opponent_system_contains_entire_level_scale_and_current_assignment(monkeypatch, level, rank):

    captured = []

    async def call(**kwargs):
        captured.append(kwargs)
        return "先比较部署成本，再决定是否拆分。"

    monkeypatch.setattr(debate_ai, "resolve_and_call_ai_text", call)
    context = {
        "side": "con",
        "opponent_level": level,
        "topic": {"pro_position": "保留单体", "con_position": "拆分服务"},
    }
    await debate_ai.speech(None, uuid4(), context)
    system = captured[-1]["messages"][0]["content"]
    assert f"{rank}/3: {level}" in system
    assert 'position: "拆分服务"' in system
    assert 'advocates: "保留单体"' in system
    for key in ["beginner", "standard", "expert"]:
        assert key in system
    assert "120" in system and captured[-1]["max_tokens"] == 350
    await debate_ai.speech(None, uuid4(), context, assist=True)
    assert "Opponent reasoning level" not in captured[-1]["messages"][0]["content"]


@pytest.mark.parametrize("assist", [False, True])
async def test_speech_receives_previous_fact_corrections(monkeypatch, assist):
    captured = {}

    async def call(**kwargs):
        captured.update(kwargs)
        return "普通查询不受行锁阻塞，应比较冲突重试与锁等待的成本。"

    monkeypatch.setattr(debate_ai, "resolve_and_call_ai_text", call)
    verification = {
        "message_id": str(uuid4()),
        "verdict": "refuted",
        "findings": "行锁不会阻塞普通快照查询",
        "sources": [],
    }
    await debate_ai.speech(
        None,
        uuid4(),
        {"side": "con", "topic": {}, "recent_messages": [], "previous_verifications": [verification]},
        assist=assist,
    )
    system = captured["messages"][0]["content"]
    assert "行锁不会阻塞普通快照查询" in system and '"verdict": "refuted"' in system
    assert "Respect previous_verifications" in system


@pytest.mark.parametrize("assist", [False, True])
async def test_speech_uses_chronological_openai_roles_relative_to_assigned_side(monkeypatch, assist):

    captured = {}

    async def call(**kwargs):
        captured.update(kwargs)
        return "先比较同一业务约束下的部署成本。"

    monkeypatch.setattr(debate_ai, "resolve_and_call_ai_text", call)
    own = {"id": "own-1", "sequence": 1, "side": "con", "content": "本方前一次发言"}
    opponent = {"id": "opponent-2", "sequence": 2, "side": "pro", "content": "对方的明确质疑"}
    await debate_ai.speech(
        None,
        uuid4(),
        {
            "side": "con",
            "opponent_level": "standard",
            "topic": {
                "title": "架构取舍",
                "sources": [{"fact": "unverified 27%"}],
                "reason": "private selection reason",
            },
            "sources": [{"url": "https://example.com/read", "title": "资料", "fact": "unverified 27%"}],
            "recent_messages": [opponent, own, opponent],
            "round_number": 3,
            "round_limit": 3,
            "last_response": True,
        },
        assist=assist,
    )
    messages = captured["messages"]
    assert [m["role"] for m in messages] == ["system", "assistant", "user"]
    assert messages[1]["content"] == own["content"]
    assert messages[2]["content"] == opponent["content"]
    assert messages[1]["name"] == "con" and messages[2]["name"] == "pro"
    assert "架构取舍" in messages[0]["content"]
    assert '"round_number": 3' in messages[0]["content"]
    assert '"round_limit": 3' in messages[0]["content"]
    assert '"last_response": true' in messages[0]["content"]
    assert "unverified 27%" not in messages[0]["content"]
    assert "private selection reason" not in messages[0]["content"]
    assert '"recent_messages"' not in messages[0]["content"]
    assert '"sequence"' not in messages[2]["content"]


async def test_opening_has_explicit_controller_request_without_fabricated_history(monkeypatch):
    from app.prompts.debate_prompts import OPENING_REQUEST

    captured = {}

    async def call(**kwargs):
        captured.update(kwargs)
        return "本场应先考虑当前团队的维护能力。"

    monkeypatch.setattr(debate_ai, "resolve_and_call_ai_text", call)
    await debate_ai.speech(None, uuid4(), {"side": "pro", "topic": {}, "recent_messages": []})
    assert [m["role"] for m in captured["messages"]] == ["system", "user"]
    assert captured["messages"][1]["content"] == OPENING_REQUEST


@pytest.mark.parametrize("assist", [False, True])
async def test_speech_accepts_plain_text_without_requesting_json(monkeypatch, assist):
    text = "当前团队应优先控制运维成本，先采用单体架构。"
    create = AsyncMock(return_value=SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))]))

    async def resolve(**kwargs):
        assert kwargs["function_point"] == ("debate_assist" if assist else "debate_opponent")
        return SimpleNamespace(
            client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
            model="test",
            enable_thinking=False,
            temperature=0.6,
            user_profile_block="",
        )

    monkeypatch.setattr("app.services.model_resolver.resolve_ai_call", resolve)
    value = await debate_ai.speech(None, uuid4(), {"side": "pro", "topic": {}}, assist=assist)
    assert value.content == text
    create.assert_awaited_once()
    request = create.call_args.kwargs
    assert "response_format" not in request
    assert "schema" not in request
    system = request["messages"][0]["content"]
    assert "plain text" in system
    assert "json" not in system.lower() and "schema" not in system.lower()


@pytest.mark.parametrize("invalid", [" \n\t", "论" * 121, "UPDATE " * 18])
@pytest.mark.parametrize("recover", [True, False])
async def test_plain_text_speech_rewrites_invalid_length_without_truncation(monkeypatch, invalid, recover):
    from app.services.ai_call import AIResponseError

    valid = "先保留单体，等业务边界稳定后再评估拆分。"
    call = AsyncMock(side_effect=[invalid, valid] if recover else [invalid] * 3)
    review = AsyncMock(return_value=SimpleNamespace(approved=True))
    monkeypatch.setattr(debate_ai, "resolve_and_call_ai_text", call)
    monkeypatch.setattr(debate_ai, "review_speech", review)
    if recover:
        value = await debate_ai.speech(None, uuid4(), {"side": "pro", "topic": {}})
        assert value.content == valid
        assert call.await_count == 2
        review.assert_awaited_once()
        assert review.call_args.args[2]["draft"] == valid
        correction = call.call_args.kwargs["messages"][0]["content"]
        assert "within 120 characters" in correction
        assert "json" not in correction.lower() and "schema" not in correction.lower()
    else:
        with pytest.raises(AIResponseError, match="字数"):
            await debate_ai.speech(None, uuid4(), {"side": "pro", "topic": {}})
        assert call.await_count == 3
        review.assert_not_awaited()


@pytest.mark.parametrize("recover", [True, False])
async def test_unpublished_speech_is_rewritten_after_failed_stance_review(monkeypatch, recover):
    from app.schemas.debate import DebateSpeechReview
    from app.services.ai_call import AIResponseError

    drafts = []

    async def call(**kwargs):
        drafts.append(kwargs["messages"])
        return "应先采用微服务，保留模块独立演进空间。" if len(drafts) > 1 else "应该保留单体。"

    async def review(_db, _uid, context):
        assert context["assigned_position"] == "采用微服务"
        assert "opponent_level" not in context
        approved = recover and len(drafts) > 1
        return DebateSpeechReview(
            draft_conclusion=context["draft"],
            stance_consistent=approved,
            issues=[] if approved else ["The draft supports the opposite policy; argue FOR microservices."],
        )

    monkeypatch.setattr(debate_ai, "resolve_and_call_ai_text", call)
    monkeypatch.setattr(debate_ai, "review_speech", review)
    context = {
        "side": "con",
        "opponent_level": "expert",
        "topic": {"pro_position": "保留单体", "con_position": "采用微服务"},
        "recent_messages": [{"id": "opponent", "sequence": 1, "side": "pro", "content": "单体部署简单。"}],
    }
    if recover:
        value = await debate_ai.speech(None, uuid4(), context)
        assert value.content.startswith("应先采用微服务") and len(drafts) == 2
        assert [m["role"] for m in drafts[1]] == ["system", "user"]
        assert "Application revision instruction" in drafts[1][0]["content"]
        assert "opposite policy" in drafts[1][0]["content"]
        assert '"采用微服务"' in drafts[1][0]["content"]
        assert drafts[1][-1]["content"] == "单体部署简单。"
    else:
        with pytest.raises(AIResponseError, match="立场"):
            await debate_ai.speech(None, uuid4(), context)
        assert len(drafts) == 3


async def test_custom_topic_check_uses_public_context_and_existing_review_model(monkeypatch):
    from app.schemas.debate import DebateCustomCheck

    captured = {}

    async def call(**kwargs):
        captured.update(kwargs)
        return DebateCustomCheck(suitable=True)

    monkeypatch.setattr(debate_ai, "resolve_and_call_ai_json_schema", call)
    result = await debate_ai.check_custom_topic(
        None,
        uuid4(),
        {
            "goal": "软件架构",
            "knowledge_points": [],
            "custom_title": "初创团队是否应该采用微服务？",
            "learning_snapshot": "private learner material",
        },
    )
    assert result.suitable
    assert captured["function_point"] == "debate_topic_review"
    assert "private learner material" not in str(captured["messages"])
    assert "BEFORE designing a scenario" in captured["messages"][0]["content"]
