"""Unit tests for the agent loop executor (AgentRunner).

覆盖「沉默即完成」协议: 模型不再调用工具即声明完工, 由调用方的 completion_check
核对产物, 不合格则驳回并把缺陷清单回注到同一会话继续跑。
纯 mock, 不触库。
"""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from app.services.agent_runner import AgentError, AgentRunner
from pydantic import BaseModel, Field


class _EchoParams(BaseModel):
    text: str = Field(description="Text to echo")


class _AddParams(BaseModel):
    a: int = Field(description="First number")
    b: int = Field(description="Second number")


@pytest.fixture
def mock_client():
    """Return a mock AsyncOpenAI client."""
    return MagicMock()


def _make_response(content="", tool_calls=None, total_tokens=10):
    """Build a mock chat completion response."""
    resp = MagicMock()
    choice = MagicMock()
    message = MagicMock()
    message.content = content
    message.tool_calls = tool_calls
    choice.message = message
    resp.choices = [choice]
    resp.usage = MagicMock()
    resp.usage.total_tokens = total_tokens
    return resp


def _silent(content="", total_tokens=10):
    """Build a tool-call-less response — under the new protocol this means 'finished'."""
    return _make_response(content=content, tool_calls=None, total_tokens=total_tokens)


def _make_tool_call(call_id, func_name, func_args):
    """Build a mock tool call object."""
    tc = MagicMock()
    tc.id = call_id
    tc.function = MagicMock()
    tc.function.name = func_name
    tc.function.arguments = json.dumps(func_args) if isinstance(func_args, dict) else func_args
    return tc


def _make_chunk(content=None, reasoning=None, tool_calls=None, usage_tokens=None):
    """Build a mock stream chunk.

    Every optional attribute is set explicitly — MagicMock auto-attributes are
    truthy and would otherwise be mistaken for real deltas / usage.
    """
    delta = MagicMock()
    delta.content = content
    delta.reasoning_content = reasoning
    delta.tool_calls = tool_calls
    chunk = MagicMock()
    chunk.choices = [MagicMock(delta=delta)]
    chunk.usage = MagicMock() if usage_tokens is not None else None
    if usage_tokens is not None:
        chunk.usage.total_tokens = usage_tokens
    return chunk


def _make_tc_delta(index, call_id=None, name=None, arguments=None):
    """Build a mock streaming tool_call delta."""
    tc = MagicMock()
    tc.index = index
    tc.id = call_id
    tc.function = MagicMock()
    tc.function.name = name
    tc.function.arguments = arguments
    return tc


def _stream(chunks):
    """Wrap chunks in an async generator, as the SDK's streaming response does."""

    async def _gen():
        for c in chunks:
            yield c

    return _gen()


# ---------------------------------------------------------------------------
# 沉默即完成
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_silent_first_turn_completes(mock_client):
    """首轮就沉默 -> 立即完工, final_text 携带模型最后一轮正文。"""
    mock_client.chat.completions.create = AsyncMock(return_value=_silent("我已完成。", total_tokens=50))

    runner = AgentRunner(client=mock_client, model="test-model")
    result = await runner.run(system_prompt="You are a test agent.", user_message="Do nothing.")

    assert result.final_text == "我已完成。"
    assert result.iterations == 1
    assert result.total_tokens == 50
    assert result.completion_rounds == 0


@pytest.mark.asyncio
async def test_agent_calls_tool_then_goes_silent(mock_client):
    """调用工具后沉默 -> 工具结果已执行, 循环正常收尾。"""
    echo_called = []

    async def echo_handler(params):
        echo_called.append(params.text)
        return f"Echo: {params.text}"

    runner = AgentRunner(client=mock_client, model="test-model")
    runner.register_tool("echo", "Echo text back", _EchoParams, echo_handler)

    resp1 = _make_response(tool_calls=[_make_tool_call("tc1", "echo", {"text": "hello"})], total_tokens=30)
    resp2 = _silent("Echoed hello", total_tokens=20)
    mock_client.chat.completions.create = AsyncMock(side_effect=[resp1, resp2])

    result = await runner.run(system_prompt="Test", user_message="Echo 'hello'")

    assert echo_called == ["hello"]
    assert result.final_text == "Echoed hello"
    assert result.iterations == 2
    assert result.total_tokens == 50


@pytest.mark.asyncio
async def test_no_nudge_message_is_sent_on_silence(mock_client):
    """沉默不再触发旧的通用提醒文案 (该机制已被 completion_check 取代)。"""
    mock_client.chat.completions.create = AsyncMock(return_value=_silent("done talking"))

    runner = AgentRunner(client=mock_client, model="test-model")
    await runner.run(system_prompt="Test", user_message="Do something")

    assert mock_client.chat.completions.create.call_count == 1
    messages = mock_client.chat.completions.create.call_args_list[0][1]["messages"]
    assert not any("must use the available tools" in (m.get("content") or "") for m in messages)


@pytest.mark.asyncio
async def test_max_iterations_exceeded_when_model_never_stops(mock_client):
    """模型每轮都调工具、永不沉默 -> 撞 max_iterations 抛 AgentError。"""
    resp = _make_response(tool_calls=[_make_tool_call("tc", "echo", {"text": "again"})])
    mock_client.chat.completions.create = AsyncMock(return_value=resp)

    async def echo_handler(params):
        return "ok"

    runner = AgentRunner(client=mock_client, model="test-model")
    runner.register_tool("echo", "Echo text", _EchoParams, echo_handler)

    with pytest.raises(AgentError, match="最大迭代次数"):
        await runner.run(system_prompt="Test", user_message="Loop forever", max_iterations=4)

    assert mock_client.chat.completions.create.call_count == 4


# ---------------------------------------------------------------------------
# completion_check: 程序侧驳回完工声明
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_completion_check_accepts_when_no_deficiencies(mock_client):
    """回调返回 None -> 沉默被接受, 不注入。"""
    seen = []

    async def check(final_text):
        seen.append(final_text)
        return None

    mock_client.chat.completions.create = AsyncMock(return_value=_silent("finished"))
    runner = AgentRunner(client=mock_client, model="test-model")
    result = await runner.run(system_prompt="Test", user_message="Go", completion_check=check)

    assert seen == ["finished"]
    assert result.completion_rounds == 0
    assert mock_client.chat.completions.create.call_count == 1


@pytest.mark.asyncio
async def test_completion_check_injects_deficiencies_then_accepts(mock_client):
    """回调首轮驳回 -> 缺陷清单以 user 消息回注, 次轮通过。"""
    calls_made = []

    async def check(final_text):
        calls_made.append(final_text)
        if len(calls_made) == 1:
            return ["缺少第 2 节《收尾》", "总字数不足"]
        return None

    mock_client.chat.completions.create = AsyncMock(side_effect=[_silent("写完了"), _silent("补完了")])
    runner = AgentRunner(client=mock_client, model="test-model")
    result = await runner.run(system_prompt="Test", user_message="Go", completion_check=check)

    assert result.completion_rounds == 1
    assert result.iterations == 2
    assert mock_client.chat.completions.create.call_count == 2

    # 第二次请求的消息里必须带上注入的缺陷清单
    second_messages = mock_client.chat.completions.create.call_args_list[1][1]["messages"]
    injected = [m for m in second_messages if m.get("role") == "user"][-1]["content"]
    assert "系统校验结果" in injected
    assert "1. 缺少第 2 节《收尾》" in injected
    assert "2. 总字数不足" in injected
    assert "停止调用工具" in injected


@pytest.mark.asyncio
async def test_completion_check_round_cap_is_enforced(mock_client):
    """回调永远驳回 -> max_completion_rounds 兜底, 之后接受当前产物。"""

    async def always_reject(final_text):
        return ["还是不行"]

    mock_client.chat.completions.create = AsyncMock(return_value=_silent("嗯"))
    runner = AgentRunner(client=mock_client, model="test-model")
    result = await runner.run(
        system_prompt="Test",
        user_message="Go",
        completion_check=always_reject,
        max_completion_rounds=2,
    )

    # 2 次注入 + 1 次最终接受 = 3 轮
    assert result.completion_rounds == 2
    assert mock_client.chat.completions.create.call_count == 3
    assert result.iterations == 3


@pytest.mark.asyncio
async def test_completion_check_exception_fails_open(mock_client):
    """回调自身抛异常 -> fail-open 视为通过 (调用方循环后还会再核对)。"""

    async def broken_check(final_text):
        raise RuntimeError("verifier blew up")

    mock_client.chat.completions.create = AsyncMock(return_value=_silent("finished"))
    runner = AgentRunner(client=mock_client, model="test-model")
    result = await runner.run(system_prompt="Test", user_message="Go", completion_check=broken_check)

    assert result.completion_rounds == 0
    assert result.final_text == "finished"


@pytest.mark.asyncio
async def test_tools_still_execute_after_deficiency_injection(mock_client):
    """注入缺陷后模型继续用工具, 工具照常执行。"""
    appended = []
    rounds = []

    async def append_handler(params):
        appended.append(params.text)
        return "appended"

    async def check(final_text):
        rounds.append(1)
        # 第一次沉默时还没有产物 -> 驳回; 工具执行过后 -> 通过
        return None if appended else ["一节都没写"]

    resp1 = _silent("我觉得写完了")
    resp2 = _make_response(tool_calls=[_make_tool_call("tc1", "append", {"text": "第 1 节"})])
    resp3 = _silent("这次真写完了")
    mock_client.chat.completions.create = AsyncMock(side_effect=[resp1, resp2, resp3])

    runner = AgentRunner(client=mock_client, model="test-model")
    runner.register_tool("append", "Append a section", _EchoParams, append_handler)
    result = await runner.run(system_prompt="Test", user_message="Go", completion_check=check)

    assert appended == ["第 1 节"]
    assert result.completion_rounds == 1
    assert result.iterations == 3
    assert len(rounds) == 2


# ---------------------------------------------------------------------------
# 已废弃的 done 工具
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_legacy_done_call_returns_migration_hint(mock_client):
    """模型幻觉出旧的 done 调用 -> 收到定向迁移提示而非通用 unknown-tool 报错。"""
    resp1 = _make_response(tool_calls=[_make_tool_call("tc1", "done", {"summary": "全部完成"})])
    resp2 = _silent("好的")
    mock_client.chat.completions.create = AsyncMock(side_effect=[resp1, resp2])

    runner = AgentRunner(client=mock_client, model="test-model")
    result = await runner.run(system_prompt="Test", user_message="Go")

    assert result.iterations == 2
    tool_messages = [
        m for m in mock_client.chat.completions.create.call_args_list[1][1]["messages"] if m.get("role") == "tool"
    ]
    assert "no longer exists" in tool_messages[0]["content"]
    assert "WITHOUT any tool calls" in tool_messages[0]["content"]


@pytest.mark.asyncio
async def test_register_done_name_is_now_allowed(mock_client):
    """done 不再是保留名; 显式注册后走真实 handler, 不触发迁移提示。"""
    handled = []

    async def done_handler(params):
        handled.append(params.text)
        return "real handler ran"

    resp1 = _make_response(tool_calls=[_make_tool_call("tc1", "done", {"text": "x"})])
    resp2 = _silent()
    mock_client.chat.completions.create = AsyncMock(side_effect=[resp1, resp2])

    runner = AgentRunner(client=mock_client, model="test-model")
    runner.register_tool("done", "A caller-defined tool that happens to be named done", _EchoParams, done_handler)
    await runner.run(system_prompt="Test", user_message="Go")

    assert handled == ["x"]
    tool_messages = [
        m for m in mock_client.chat.completions.create.call_args_list[1][1]["messages"] if m.get("role") == "tool"
    ]
    assert tool_messages[0]["content"] == "real handler ran"


# ---------------------------------------------------------------------------
# 工具错误处理 (原样保留, 末轮改为沉默)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tool_execution_error_returned_to_agent(mock_client):
    """If a tool handler raises, the error message is returned to the agent."""

    async def failing_handler(params):
        raise ValueError("Something went wrong")

    runner = AgentRunner(client=mock_client, model="test-model")
    runner.register_tool("fail_tool", "A tool that fails", _EchoParams, failing_handler)

    resp1 = _make_response(tool_calls=[_make_tool_call("tc1", "fail_tool", {"text": "boom"})], total_tokens=20)
    resp2 = _silent("Recovered from error", total_tokens=10)
    mock_client.chat.completions.create = AsyncMock(side_effect=[resp1, resp2])

    await runner.run(system_prompt="Test", user_message="Try fail_tool")

    second_call_messages = mock_client.chat.completions.create.call_args_list[1][1]["messages"]
    tool_messages = [m for m in second_call_messages if m.get("role") == "tool"]
    assert len(tool_messages) == 1
    assert "ValueError" in tool_messages[0]["content"]
    assert "Something went wrong" in tool_messages[0]["content"]


@pytest.mark.asyncio
async def test_unknown_tool_returns_error(mock_client):
    """Calling an unregistered tool returns an error message to the agent."""
    runner = AgentRunner(client=mock_client, model="test-model")

    resp1 = _make_response(tool_calls=[_make_tool_call("tc1", "nonexistent", {"x": 1})], total_tokens=15)
    resp2 = _silent("Done", total_tokens=10)
    mock_client.chat.completions.create = AsyncMock(side_effect=[resp1, resp2])

    await runner.run(system_prompt="Test", user_message="Try unknown tool")

    second_call_messages = mock_client.chat.completions.create.call_args_list[1][1]["messages"]
    tool_messages = [m for m in second_call_messages if m.get("role") == "tool"]
    assert "Unknown tool" in tool_messages[0]["content"]


@pytest.mark.asyncio
async def test_multiple_tool_calls_in_single_turn(mock_client):
    """Agent can call multiple tools in a single turn — all of them execute."""
    results = []

    async def echo_handler(params):
        results.append(("echo", params.text))
        return f"Echo: {params.text}"

    async def add_handler(params):
        results.append(("add", params.a + params.b))
        return str(params.a + params.b)

    runner = AgentRunner(client=mock_client, model="test-model")
    runner.register_tool("echo", "Echo text", _EchoParams, echo_handler)
    runner.register_tool("add", "Add numbers", _AddParams, add_handler)

    resp1 = _make_response(
        tool_calls=[
            _make_tool_call("tc1", "echo", {"text": "hi"}),
            _make_tool_call("tc2", "add", {"a": 3, "b": 4}),
        ],
        total_tokens=40,
    )
    resp2 = _silent("Done", total_tokens=10)
    mock_client.chat.completions.create = AsyncMock(side_effect=[resp1, resp2])

    result = await runner.run(system_prompt="Test", user_message="Use both tools")

    assert ("echo", "hi") in results
    assert ("add", 7) in results
    assert result.iterations == 2


@pytest.mark.asyncio
async def test_all_batched_tool_calls_get_results(mock_client):
    """同一批里排在后面的调用不再被跳过 (旧协议下 done 会作废它们)。"""
    executed = []

    async def echo_handler(params):
        executed.append(params.text)
        return "ok"

    runner = AgentRunner(client=mock_client, model="test-model")
    runner.register_tool("echo", "Echo text", _EchoParams, echo_handler)

    resp1 = _make_response(
        tool_calls=[
            _make_tool_call("tc1", "echo", {"text": "first"}),
            _make_tool_call("tc2", "echo", {"text": "second"}),
            _make_tool_call("tc3", "echo", {"text": "third"}),
        ]
    )
    mock_client.chat.completions.create = AsyncMock(side_effect=[resp1, _silent()])

    await runner.run(system_prompt="Test", user_message="Go")

    assert executed == ["first", "second", "third"]
    tool_messages = [
        m for m in mock_client.chat.completions.create.call_args_list[1][1]["messages"] if m.get("role") == "tool"
    ]
    assert len(tool_messages) == 3
    assert not any("skipped" in m["content"] for m in tool_messages)


# ---------------------------------------------------------------------------
# API 参数与重试
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_api_error_raises_agent_error(mock_client):
    """API call failures are wrapped in AgentError."""
    mock_client.chat.completions.create = AsyncMock(side_effect=ConnectionError("Network down"))

    runner = AgentRunner(client=mock_client, model="test-model")

    with pytest.raises(AgentError, match="API 调用失败"):
        await runner.run(system_prompt="Test", user_message="Do something")


@pytest.mark.asyncio
async def test_enable_search_added_to_extra_body(mock_client):
    """enable_search=True 时 extra_body 携带联网搜索开关 (百炼平台特性)。"""
    mock_client.chat.completions.create = AsyncMock(return_value=_silent())

    runner = AgentRunner(client=mock_client, model="test-model", enable_search=True)
    await runner.run(system_prompt="Test", user_message="Do nothing.")

    kwargs = mock_client.chat.completions.create.call_args_list[0][1]
    assert kwargs["extra_body"]["enable_search"] is True
    assert kwargs["extra_body"]["enable_thinking"] is False


@pytest.mark.asyncio
async def test_extra_body_omits_search_by_default(mock_client):
    """默认不开搜索时 extra_body 不含该键 (避免向非百炼端点发送未知键)。"""
    mock_client.chat.completions.create = AsyncMock(return_value=_silent())

    runner = AgentRunner(client=mock_client, model="test-model")
    await runner.run(system_prompt="Test", user_message="Do nothing.")

    kwargs = mock_client.chat.completions.create.call_args_list[0][1]
    assert "enable_search" not in kwargs["extra_body"]


@pytest.mark.asyncio
async def test_request_timeout_passed_to_create(mock_client):
    """request_timeout 设置后透传给每次 create 调用。"""
    mock_client.chat.completions.create = AsyncMock(return_value=_silent())

    runner = AgentRunner(client=mock_client, model="test-model", request_timeout=180.0)
    await runner.run(system_prompt="Test", user_message="Do nothing.")

    kwargs = mock_client.chat.completions.create.call_args_list[0][1]
    assert kwargs["timeout"] == 180.0

    # 未设置时不传 timeout (沿用 SDK 默认)
    mock_client.chat.completions.create.reset_mock()
    runner_default = AgentRunner(client=mock_client, model="test-model")
    await runner_default.run(system_prompt="Test", user_message="Do nothing.")
    kwargs = mock_client.chat.completions.create.call_args_list[0][1]
    assert "timeout" not in kwargs


@pytest.mark.asyncio
async def test_turn_retry_on_transient_failure(mock_client):
    """单轮 API 瞬时失败后重试成功, 循环正常完成。"""
    mock_client.chat.completions.create = AsyncMock(
        side_effect=[ConnectionError("stream stalled"), _silent("recovered")]
    )

    runner = AgentRunner(client=mock_client, model="test-model", max_turn_retries=2)
    result = await runner.run(system_prompt="Test", user_message="Do nothing.")

    assert result.final_text == "recovered"
    assert result.iterations == 1
    assert mock_client.chat.completions.create.call_count == 2


@pytest.mark.asyncio
async def test_turn_retry_exhausted_raises_agent_error(mock_client):
    """重试耗尽后抛 AgentError, 且总尝试次数 = 1 + max_turn_retries。"""
    mock_client.chat.completions.create = AsyncMock(side_effect=ConnectionError("down"))

    runner = AgentRunner(client=mock_client, model="test-model", max_turn_retries=1)
    with pytest.raises(AgentError, match="API 调用失败"):
        await runner.run(system_prompt="Test", user_message="Do something")

    assert mock_client.chat.completions.create.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["json", "validation", "handler"])
async def test_selected_mutating_tool_errors_abort_before_later_calls_or_reply(mock_client, failure):
    params = {"json": "{invalid", "validation": {}, "handler": {"text": "hello"}}[failure]
    mock_client.chat.completions.create = AsyncMock(
        return_value=_make_response(
            tool_calls=[_make_tool_call("c1", "echo", params), _make_tool_call("c2", "echo", {"text": "must not run"})]
        )
    )
    handler = AsyncMock(side_effect=ValueError("mutation rejected"))
    runner = AgentRunner(
        client=mock_client, model="test-model", max_turn_retries=1, abort_on_tool_error=frozenset({"echo"})
    )
    runner.register_tool("echo", "Echo", _EchoParams, handler)
    with pytest.raises(AgentError):
        await runner.run(user_message="Change something")
    assert mock_client.chat.completions.create.call_count == 1
    assert handler.await_count == (1 if failure == "handler" else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["json", "validation", "handler"])
async def test_opt_in_tool_feedback_allows_bounded_correction(mock_client, failure):
    bad = {"json": "{invalid", "validation": {}, "handler": {"text": "bad"}}[failure]
    mock_client.chat.completions.create = AsyncMock(
        side_effect=[
            _make_response(tool_calls=[_make_tool_call("bad", "echo", bad)]),
            _make_response(tool_calls=[_make_tool_call("fixed", "echo", {"text": "fixed"})]),
            _silent("完成"),
        ]
    )

    async def handler(params):
        if params.text == "bad":
            raise ValueError("expected fixed")
        return params.text

    runner = AgentRunner(
        client=mock_client,
        model="test",
        abort_on_tool_error=frozenset({"echo"}),
        tool_error_feedback=lambda name, error: json.dumps({"status": "rejected", "tool": name, "error": error}),
        max_tool_corrections=2,
    )
    runner.register_tool("echo", "Echo", _EchoParams, handler)
    assert (await runner.run(user_message="执行")).final_text == "完成"
    messages = mock_client.chat.completions.create.call_args_list[1].kwargs["messages"]
    feedback = next(m for m in messages if m.get("tool_call_id") == "bad")
    assert json.loads(feedback["content"])["status"] == "rejected"


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["unresolved", "exhausted", "unexpected"])
async def test_correction_cannot_finish_with_errors_or_retry_unexpected_failures(mock_client, failure):
    bad = _make_response(tool_calls=[_make_tool_call("bad", "echo", {})])
    replies = [bad, _silent("假装完成")] if failure == "unresolved" else [bad, bad, bad]
    if failure == "unexpected":
        replies = [_make_response(tool_calls=[_make_tool_call("fatal", "echo", {"text": "valid"})])]
    mock_client.chat.completions.create = AsyncMock(side_effect=replies)
    runner = AgentRunner(
        client=mock_client,
        model="test",
        abort_on_tool_error=frozenset({"echo"}),
        tool_error_feedback=lambda name, error: error,
        max_tool_corrections=2,
    )
    runner.register_tool("echo", "Echo", _EchoParams, AsyncMock(side_effect=RuntimeError("unexpected failure")))
    with pytest.raises(AgentError):
        await runner.run(user_message="执行")
    assert mock_client.chat.completions.create.call_count == len(replies)


# ---------------------------------------------------------------------------
# 流式单轮 (_run_stream_turn) — 预定流水线走这条路径
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stream_silent_turn_assembles_final_text(mock_client):
    """流式沉默轮: 正文增量拼成 final_text, 思考内容随消息回传, usage 取末块。"""
    chunks = [
        _make_chunk(reasoning="让我想想"),
        _make_chunk(reasoning="，还差什么"),
        _make_chunk(content="文稿已完成"),
        _make_chunk(content="，全部 3 节。"),
        _make_chunk(usage_tokens=77),
    ]
    mock_client.chat.completions.create = AsyncMock(return_value=_stream(chunks))

    runner = AgentRunner(client=mock_client, model="test-model", stream=True, enable_thinking=True)
    result = await runner.run(system_prompt="Test", user_message="Go")

    assert result.final_text == "文稿已完成，全部 3 节。"
    assert result.total_tokens == 77
    assert result.iterations == 1

    # 思考内容应回传以支持多轮推理
    assistant_msg = mock_client.chat.completions.create.call_args_list[0][1]["messages"][-1]
    assert assistant_msg["reasoning_content"] == "让我想想，还差什么"
    assert "tool_calls" not in assistant_msg

    kwargs = mock_client.chat.completions.create.call_args_list[0][1]
    assert kwargs["stream"] is True
    assert kwargs["stream_options"] == {"include_usage": True}


@pytest.mark.asyncio
async def test_stream_tool_call_deltas_accumulated_by_index(mock_client):
    """流式工具调用: arguments 分片按 index 累积拼接, 并行调用互不串扰。"""
    turn1 = [
        _make_chunk(tool_calls=[_make_tc_delta(0, call_id="c1", name="echo")]),
        _make_chunk(tool_calls=[_make_tc_delta(0, arguments='{"text": ')]),
        _make_chunk(tool_calls=[_make_tc_delta(0, arguments='"hello"}')]),
        _make_chunk(tool_calls=[_make_tc_delta(1, call_id="c2", name="add")]),
        _make_chunk(tool_calls=[_make_tc_delta(1, arguments='{"a": 1, "b": 2}')]),
        _make_chunk(usage_tokens=40),
    ]
    turn2 = [_make_chunk(content="收尾"), _make_chunk(usage_tokens=5)]
    mock_client.chat.completions.create = AsyncMock(side_effect=[_stream(turn1), _stream(turn2)])

    executed = []

    async def echo_handler(params):
        executed.append(("echo", params.text))
        return "ok"

    async def add_handler(params):
        executed.append(("add", params.a + params.b))
        return "ok"

    runner = AgentRunner(client=mock_client, model="test-model", stream=True)
    runner.register_tool("echo", "Echo text", _EchoParams, echo_handler)
    runner.register_tool("add", "Add numbers", _AddParams, add_handler)

    result = await runner.run(system_prompt="Test", user_message="Go")

    assert executed == [("echo", "hello"), ("add", 3)]
    assert result.final_text == "收尾"
    assert result.total_tokens == 45
    assert result.iterations == 2


@pytest.mark.asyncio
async def test_stream_completion_check_injection(mock_client):
    """流式路径同样走 completion_check: 沉默被驳回后注入并续跑。"""
    attempts = []

    async def check(final_text):
        attempts.append(final_text)
        return ["第 1 节缺失"] if len(attempts) == 1 else None

    turn1 = [_make_chunk(content="写完了"), _make_chunk(usage_tokens=10)]
    turn2 = [_make_chunk(content="补上了"), _make_chunk(usage_tokens=10)]
    mock_client.chat.completions.create = AsyncMock(side_effect=[_stream(turn1), _stream(turn2)])

    runner = AgentRunner(client=mock_client, model="test-model", stream=True)
    result = await runner.run(system_prompt="Test", user_message="Go", completion_check=check)

    assert attempts == ["写完了", "补上了"]
    assert result.completion_rounds == 1
    injected = [
        m for m in mock_client.chat.completions.create.call_args_list[1][1]["messages"] if m.get("role") == "user"
    ][-1]
    assert "第 1 节缺失" in injected["content"]


# ---------------------------------------------------------------------------
# 预构建 messages 与空工具列表 (问一问多轮对话场景)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_accepts_prefabricated_messages(mock_client):
    """传入 messages 时以其为初始对话 (多轮历史), 忽略 system_prompt/user_message。"""
    mock_client.chat.completions.create = AsyncMock(return_value=_silent("最终回答", total_tokens=20))

    history = [
        {"role": "system", "content": "多轮系统提示"},
        {"role": "assistant", "content": "历史AI回复"},
        {"role": "user", "content": "历史用户提问"},
        {"role": "user", "content": "当前提问"},
    ]
    runner = AgentRunner(client=mock_client, model="test-model")
    result = await runner.run(messages=history)

    assert result.final_text == "最终回答"
    sent = mock_client.chat.completions.create.call_args_list[0][1]["messages"]
    # 前 4 条即传入历史 (未额外拼接 system_prompt/user_message);
    # 循环收尾后同一列表会追加 assistant 消息, 故只核对前缀
    assert sent[:4] == history
    assert sent[0]["content"] == "多轮系统提示"


@pytest.mark.asyncio
async def test_prefabricated_messages_not_mutated_for_caller(mock_client):
    """run() 复制传入列表, 调用方原始 messages 不被追加污染。"""
    turn1 = _make_response(tool_calls=[_make_tool_call("tc1", "echo", {"text": "hi"})])
    turn2 = _silent("done")
    mock_client.chat.completions.create = AsyncMock(side_effect=[turn1, turn2])

    async def echo_handler(params):
        return "ok"

    runner = AgentRunner(client=mock_client, model="test-model")
    runner.register_tool("echo", "Echo", _EchoParams, echo_handler)

    history = [{"role": "system", "content": "sp"}, {"role": "user", "content": "go"}]
    await runner.run(messages=history)
    assert len(history) == 2


@pytest.mark.asyncio
async def test_tools_kwarg_omitted_when_no_tools_registered(mock_client):
    """未注册工具时请求不携带 tools 键 (空数组在部分兼容端点会报错)。"""
    mock_client.chat.completions.create = AsyncMock(return_value=_silent("ok"))

    runner = AgentRunner(client=mock_client, model="test-model")
    await runner.run(system_prompt="Test", user_message="Go")

    kwargs = mock_client.chat.completions.create.call_args_list[0][1]
    assert "tools" not in kwargs


@pytest.mark.asyncio
async def test_tools_kwarg_present_when_tools_registered(mock_client):
    """注册工具后请求携带 tools 定义。"""
    mock_client.chat.completions.create = AsyncMock(return_value=_silent("ok"))

    async def echo_handler(params):
        return "ok"

    runner = AgentRunner(client=mock_client, model="test-model")
    runner.register_tool("echo", "Echo", _EchoParams, echo_handler)
    await runner.run(system_prompt="Test", user_message="Go")

    kwargs = mock_client.chat.completions.create.call_args_list[0][1]
    assert [t["function"]["name"] for t in kwargs["tools"]] == ["echo"]


@pytest.mark.asyncio
async def test_budget_finalization_is_opt_in_and_fail_closed(mock_client):
    async def echo(params):
        return params.text

    mock_client.chat.completions.create = AsyncMock(
        return_value=_make_response(tool_calls=[_make_tool_call("one", "echo", {"text": "value"})])
    )
    runner = AgentRunner(client=mock_client, model="test-model")
    runner.register_tool("echo", "echo", _EchoParams, echo)
    check = AsyncMock(return_value=None)
    result = await runner.run(max_iterations=1, completion_check=check, finalize_on_budget=True)
    assert result.iterations == 1
    check.assert_awaited_once()
    with pytest.raises(AgentError):
        await runner.run(max_iterations=1, completion_check=check)
    check = AsyncMock(return_value=["产物仍缺少内容"])
    with pytest.raises(AgentError):
        await runner.run(max_iterations=1, completion_check=check, finalize_on_budget=True)
    check = AsyncMock(side_effect=RuntimeError("校验异常"))
    with pytest.raises(AgentError, match="校验失败"):
        await runner.run(max_iterations=1, completion_check=check, finalize_on_budget=True)


@pytest.mark.asyncio
async def test_validated_terminal_tool_can_stop_without_extra_tools_or_model_turn(mock_client):
    calls = []

    async def accepted(params):
        calls.append(params.text)
        return "Approved terminal result"

    mock_client.chat.completions.create = AsyncMock(
        return_value=_make_response(
            tool_calls=[
                _make_tool_call("submit", "accept", {"text": "validated"}),
                _make_tool_call("late", "accept", {"text": "must not run"}),
            ]
        )
    )
    runner = AgentRunner(client=mock_client, model="test-model")
    runner.register_tool("accept", "Accept a result", _EchoParams, accepted)
    result = await runner.run(stop_when=lambda: bool(calls))
    assert result.iterations == 1 and calls == ["validated"]
    assert mock_client.chat.completions.create.await_count == 1


@pytest.mark.asyncio
async def test_visual_tool_observation_is_visible_after_all_tool_replies(mock_client):
    from app.services.agent_runner import ToolObservation

    captured = []

    async def respond(**kwargs):
        captured.append(list(kwargs["messages"]))
        if len(captured) == 1:
            return _make_response(
                tool_calls=[
                    _make_tool_call("a", "see", {"text": "one"}),
                    _make_tool_call("b", "see", {"text": "two"}),
                ]
            )
        return _silent()

    mock_client.chat.completions.create = respond
    runner = AgentRunner(client=mock_client, model="test")

    async def see(params):
        return ToolObservation(params.text, ["data:image/png;base64,dGVzdA=="])

    runner.register_tool("see", "see pixels", _EchoParams, see)
    await runner.run(system_prompt="test", user_message="test")
    history = captured[1]
    tool_indices = [i for i, message in enumerate(history) if message["role"] == "tool"]
    image_indices = [
        i for i, message in enumerate(history) if message["role"] == "user" and isinstance(message["content"], list)
    ]
    assert len(tool_indices) == len(image_indices) == 2
    assert max(tool_indices) < min(image_indices)
    assert history[image_indices[0]]["content"][1]["type"] == "image_url"
    assert history[tool_indices[0]]["content"] == "one"


@pytest.mark.asyncio
async def test_director_request_extensions_and_history_do_not_force_json(mock_client):
    mock_client.chat.completions.create = AsyncMock(return_value=_silent("完成"))
    runner = AgentRunner(
        client=mock_client,
        model="qwen-test",
        enable_thinking=True,
        extra_body={"thinking_budget": 4096},
        history_transform=lambda messages: [*messages, {"role": "user", "content": "保存状态"}],
    )
    await runner.run(system_prompt="导演", user_message="制作当前幕")
    kwargs = mock_client.chat.completions.create.call_args.kwargs
    assert "response_format" not in kwargs
    assert kwargs["messages"][-1]["content"] == "保存状态"
    assert kwargs["extra_body"] == {"enable_thinking": True, "thinking_budget": 4096}


@pytest.mark.asyncio
async def test_token_budget_has_distinct_signal_and_preserves_tool_history(mock_client):
    from app.services.agent_runner import AgentBudgetExceededError

    mock_client.chat.completions.create = AsyncMock(
        return_value=_make_response(tool_calls=[_make_tool_call("echo1", "echo", {"text": "saved"})], total_tokens=20)
    )
    runner = AgentRunner(client=mock_client, model="test")
    handler = AsyncMock(return_value="saved")
    runner.register_tool("echo", "echo", _EchoParams, handler)
    with pytest.raises(AgentBudgetExceededError) as caught:
        await runner.run(system_prompt="test", user_message="test", max_total_tokens=10)
    assert mock_client.chat.completions.create.await_count == 1
    assert caught.value.messages[-1]["role"] == "tool"
    assert caught.value.messages[-1]["content"] == "saved"


@pytest.mark.asyncio
async def test_request_extensions_follow_current_tool_phase(mock_client):
    phase = {"budget": 2560}
    captured = []

    async def respond(**kwargs):
        captured.append(kwargs["extra_body"])
        if len(captured) == 1:
            return _make_response(tool_calls=[_make_tool_call("draw", "draw", {"text": "preview"})])
        return _silent()

    async def draw(_params):
        phase["budget"] = 1024
        return "actual preview"

    mock_client.chat.completions.create = respond
    runner = AgentRunner(
        client=mock_client,
        model="test",
        enable_thinking=True,
        extra_body={"custom": "kept"},
        extra_body_factory=lambda: {"thinking_budget": phase["budget"]},
    )
    runner.register_tool("draw", "draw", _EchoParams, draw)
    await runner.run(system_prompt="test", user_message="test")
    assert [body["thinking_budget"] for body in captured] == [2560, 1024]
    assert all(body["custom"] == "kept" and body["enable_thinking"] for body in captured)


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_native_response_format_reaches_blocking_and_stream_requests(mock_client, streaming):
    response_format = {
        "type": "json_schema",
        "json_schema": {
            "name": "result",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {"ok": {"type": "boolean"}},
                "required": ["ok"],
                "additionalProperties": False,
            },
        },
    }
    response = _stream([_make_chunk(content='{"ok":true}')]) if streaming else _silent('{"ok":true}')
    mock_client.chat.completions.create = AsyncMock(return_value=response)
    runner = AgentRunner(mock_client, "test", stream=streaming, response_format=response_format)
    result = await runner.run(user_message="Return JSON")
    assert result.final_text == '{"ok":true}'
    assert mock_client.chat.completions.create.call_args.kwargs["response_format"] == response_format
