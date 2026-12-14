"""联网工具别名：真实 SDK 请求历史、流式分片与权限/预算约束，全部离线。"""

import copy
import json
from unittest.mock import MagicMock

import httpx
import pytest
from app.services import web_tools
from app.services.agent_runner import AgentRunner
from openai import AsyncOpenAI

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize(
    ("alias", "canonical"),
    [
        ("WEB_SEARCH", "web_search"),
        ("WebSearch", "web_search"),
        (" search-web ", "web_search"),
        ("search_pro", "web_search"),
        ("SearchPro", "web_search"),
        ("web-search-tool", "web_search"),
        ("search_web_tool", "web_search"),
        ("WEB_FETCH", "web_fetch"),
        ("WebFetch", "web_fetch"),
        ("fetch_url", "web_fetch"),
        ("FetchURL", "web_fetch"),
        (" url-fetch ", "web_fetch"),
        ("fetch_web", "web_fetch"),
        ("FetchPage", "web_fetch"),
        ("fetch-webpage", "web_fetch"),
        ("read_url", "web_fetch"),
        ("ReadWebPage", "web_fetch"),
        ("web_fetch_tool", "web_fetch"),
    ],
)
async def test_web_alias_dispatches_to_canonical_mcp_tool(monkeypatch, alias, canonical):
    calls = []

    async def mcp_call(endpoint, name, arguments, timeout):
        calls.append((name, arguments))
        return "资料正文"

    monkeypatch.setattr(web_tools, "_mcp_call", mcp_call)
    runner = AgentRunner(client=MagicMock(), model="test")
    web_tools.register_web_tools(runner, include_search=True)
    arguments = {"query": "查询内容"} if canonical == "web_search" else {"url": "https://example.com/page"}
    assert await runner._execute_tool(alias, json.dumps(arguments)) == "资料正文"
    assert calls == [("search_pro" if canonical == "web_search" else "web_fetch", arguments)]
    assert [tool["function"]["name"] for tool in runner._build_tool_definitions()] == ["web_search", "web_fetch"]


@pytest.mark.parametrize("name", ["search", "fetch", "web", "web_delete", "SearchWeb", "SUBMIT_RESULT"])
async def test_aliases_do_not_enable_unregistered_or_unrelated_tools(monkeypatch, name):
    async def forbidden(*_args, **_kwargs):
        pytest.fail("Unknown names must not execute any tool")

    monkeypatch.setattr(web_tools, "_mcp_call", forbidden)
    runner = AgentRunner(client=MagicMock(), model="test")
    web_tools.register_web_tools(runner, include_search=False)
    runner.register_tool("submit_result", "Submit", web_tools.WebFetchParams, forbidden)
    assert "Unknown tool" in await runner._execute_tool(name, '{"url":"https://example.com"}')


async def test_explicit_registered_name_takes_priority_over_alias(monkeypatch):
    async def forbidden(*_args, **_kwargs):
        pytest.fail("An explicitly registered tool must not be redirected")

    async def explicit(params):
        return "Explicit tool: " + params.url

    monkeypatch.setattr(web_tools, "_mcp_call", forbidden)
    runner = AgentRunner(client=MagicMock(), model="test")
    web_tools.register_web_tools(runner, include_search=True)
    runner.register_tool("fetch_url", "A distinct, explicitly registered tool", web_tools.WebFetchParams, explicit)
    assert await runner._execute_tool("fetch_url", '{"url":"https://example.com"}') == (
        "Explicit tool: https://example.com"
    )


async def test_alias_preserves_validation_correction_state_and_budget(monkeypatch):
    calls = []
    checked_names = []
    available = True

    async def mcp_call(endpoint, name, arguments, timeout):
        calls.append(name)
        return "资料正文"

    def is_available(name):
        checked_names.append(name)
        return available

    monkeypatch.setattr(web_tools, "_mcp_call", mcp_call)
    runner = AgentRunner(
        client=MagicMock(),
        model="test",
        tool_available=is_available,
        abort_on_tool_error=frozenset({"web_fetch"}),
        tool_error_feedback=lambda name, error: f"{name}: {error}",
        max_tool_corrections=1,
    )
    web_tools.register_web_tools(runner, include_search=False)
    error = await runner._execute_tool("FETCH_URL", '{"url":""}')
    assert "web_fetch" in error and runner._pending_tool_errors == {"web_fetch"}
    assert calls == []
    assert await runner._execute_tool("ReadWebPage", '{"url":"https://example.com"}') == "资料正文"
    assert not runner._pending_tool_errors
    available = False
    assert "预算已用完" in await runner._execute_tool("WebFetch", '{"url":"https://example.com"}')
    assert calls == ["web_fetch"] and checked_names == ["web_fetch"] * 3


@pytest.mark.parametrize("stream", [False, True])
async def test_sdk_requests_preserve_complete_canonical_tool_history(monkeypatch, stream):
    requests = []
    mcp_calls = []
    old_arguments = '{"url": "https://example.com/fetch_url"}'
    history = [
        {"role": "system", "content": "离线工具测试"},
        {"role": "user", "content": "读取旧资料"},
        {
            "role": "assistant",
            "content": "",
            "reasoning_content": "fetch_url 是原始思考中的文字，应保持不变。",
            "tool_calls": [
                {
                    "id": "old",
                    "type": "function",
                    "function": {"name": "WebFetch", "arguments": old_arguments},
                }
            ],
        },
        {"role": "tool", "name": "FETCH_URL", "tool_call_id": "old", "content": "原始 fetch_url 结果"},
        {"role": "user", "content": "继续搜索和阅读资料"},
    ]
    original_history = copy.deepcopy(history)

    def tool_call(call_id, name, arguments):
        return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        assert len(requests) <= 3
        calls = (
            [
                tool_call("search-one", "SEARCH_WEB", {"query": "fetch_url examples"}),
                tool_call("fetch-one", "FETCH_URL", {"url": "https://example.com/current"}),
            ]
            if len(requests) == 1
            else [tool_call("fetch-two", "ReadWebPage", {"url": "https://example.com/next"})]
            if len(requests) == 2
            else []
        )
        thinking = f"第 {len(requests)} 轮思考，保留 fetch_url 原文。"
        finish_reason = "tool_calls" if calls else "stop"
        if not body.get("stream"):
            return httpx.Response(
                200,
                json={
                    "id": f"completion-{len(requests)}",
                    "object": "chat.completion",
                    "created": 0,
                    "model": "test",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": "" if calls else "完成",
                                "reasoning_content": thinking,
                                "tool_calls": calls or None,
                            },
                            "finish_reason": finish_reason,
                        }
                    ],
                },
            )

        deltas = [{"role": "assistant", "reasoning_content": thinking}]
        for index, call in enumerate(calls):
            name = call["function"]["name"]
            args = call["function"]["arguments"]
            # 名称和参数都拆片，必须完整拼装后再匹配别名。
            deltas.extend(
                [
                    {
                        "tool_calls": [
                            {
                                "index": index,
                                "id": call["id"],
                                "type": "function",
                                "function": {"name": name[:4], "arguments": args[:8]},
                            }
                        ]
                    },
                    {"tool_calls": [{"index": index, "function": {"name": name[4:], "arguments": args[8:]}}]},
                ]
            )
        if not calls:
            deltas.append({"content": "完成"})
        chunks = [
            {
                "id": f"completion-{len(requests)}",
                "object": "chat.completion.chunk",
                "created": 0,
                "model": "test",
                "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
            }
            for delta in deltas
        ]
        chunks.append({**chunks[0], "choices": [{"index": 0, "delta": {}, "finish_reason": finish_reason}]})
        content = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
        return httpx.Response(200, text=content, headers={"Content-Type": "text/event-stream"})

    async def mcp_call(endpoint, name, arguments, timeout):
        mcp_calls.append((name, arguments))
        return "资料正文"

    monkeypatch.setattr(web_tools, "_mcp_call", mcp_call)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http_client:
        client = AsyncOpenAI(api_key="offline-test", base_url="https://test.invalid/v1", http_client=http_client)
        runner = AgentRunner(client=client, model="test", stream=stream, enable_thinking=True)
        web_tools.register_web_tools(runner, include_search=True)
        result = await runner.run(messages=history)

    assert result.final_text == "完成" and result.iterations == 3
    assert history == original_history
    assert mcp_calls == [
        ("search_pro", {"query": "fetch_url examples"}),
        ("web_fetch", {"url": "https://example.com/current"}),
        ("web_fetch", {"url": "https://example.com/next"}),
    ]
    for index, request in enumerate(requests):
        assert [tool["function"]["name"] for tool in request["tools"]] == ["web_search", "web_fetch"]
        messages = request["messages"]
        assert messages[2]["reasoning_content"] == original_history[2]["reasoning_content"]
        assert messages[2]["tool_calls"][0]["function"] == {"name": "web_fetch", "arguments": old_arguments}
        assert messages[3] == {**original_history[3], "name": "web_fetch"}
        calls = [call for message in messages for call in message.get("tool_calls", [])]
        expected_names = ["web_fetch"] + (["web_search", "web_fetch"] if index >= 1 else [])
        if index == 2:
            expected_names.append("web_fetch")
        assert [call["function"]["name"] for call in calls] == expected_names
        results = [message for message in messages if message["role"] == "tool"]
        assert [message["tool_call_id"] for message in results] == [call["id"] for call in calls]
        if index >= 1:
            assert calls[1]["function"]["arguments"] == json.dumps({"query": "fetch_url examples"})
            assert (
                next(message for message in messages if message.get("tool_calls", [{}])[0].get("id") == "search-one")[
                    "reasoning_content"
                ]
                == "第 1 轮思考，保留 fetch_url 原文。"
            )
