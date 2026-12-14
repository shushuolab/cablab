"""web_tools (DashScope MCP 封装) 的单元测试。

纯 mock, 不触库, 不发真实网络请求: 传输层 seam `_mcp_call_raw` / `_mcp_call`
被 monkeypatch, 只验证格式化、截断、URL 校验、降级与工具注册行为。
"""

import asyncio
import json
from unittest.mock import MagicMock

import pytest
from app.services import web_tools
from app.services.agent_runner import AgentRunner
from app.services.web_tools import (
    WebFetchParams,
    WebSearchParams,
    WebToolError,
    _describe_exception,
    _format_search_results,
    register_web_tools,
    web_fetch,
    web_search,
)


class _SettingsStub:
    def __init__(self, key: str):
        self.dashscope_mcp_api_key = key


def _pages_payload(n: int = 3) -> str:
    return json.dumps(
        {
            "pages": [
                {
                    "title": f"T{i}",
                    "url": f"https://example.com/{i}",
                    "snippet": "S" * 300,
                    "hostname": "example.com",
                }
                for i in range(n)
            ]
        },
        ensure_ascii=False,
    )


def _make_runner() -> AgentRunner:
    return AgentRunner(client=MagicMock(), model="test-model")


# ---------------------------------------------------------------------------
# _format_search_results: 纯函数
# ---------------------------------------------------------------------------


def test_format_search_results_numbered_list():
    out = _format_search_results(_pages_payload(3), max_results=6, max_chars=3000)
    assert out.startswith("1. T0")
    assert "https://example.com/1" in out
    # snippet 300 字符 > 200 上限, 应被截断
    assert "S" * 200 + "..." in out
    assert "S" * 201 not in out


def test_format_search_results_respects_max_results():
    out = _format_search_results(_pages_payload(10), max_results=2, max_chars=99999)
    assert "2. T1" in out
    assert "3. T2" not in out


def test_format_search_results_empty_pages():
    assert _format_search_results(json.dumps({"pages": []}), 6, 3000) == "未找到相关搜索结果。"


def test_format_search_results_non_json_passthrough():
    assert _format_search_results("plain text result", 6, 3000) == "plain text result"


def test_format_search_results_total_cap():
    out = _format_search_results(_pages_payload(6), 6, 100)
    assert len(out) <= 103  # 截断补 "..."
    assert out.endswith("...")


def test_format_search_results_skips_junk_entries():
    raw = json.dumps({"pages": [{"title": "ok", "url": "https://a.com"}, "junk", 42]})
    out = _format_search_results(raw, 6, 3000)
    assert "1. ok" in out
    assert "junk" not in out


# ---------------------------------------------------------------------------
# web_search / web_fetch: 参数校验与降级
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_web_search_formats_pages(monkeypatch):
    calls: dict = {}

    async def fake(endpoint, tool, args, timeout):
        calls.update(endpoint=endpoint, tool=tool, args=args)
        return _pages_payload(2)

    monkeypatch.setattr(web_tools, "_mcp_call", fake)
    out = await web_search("大模型 最新进展")
    assert calls["tool"] == "search_pro"
    assert calls["args"] == {"query": "大模型 最新进展"}
    assert calls["endpoint"] == web_tools._MCP_SEARCH_URL
    assert "1. T0" in out and "2. T1" in out


@pytest.mark.asyncio
async def test_web_search_short_query_rejected_without_call(monkeypatch):
    called = False

    async def fake(*args, **kwargs):
        nonlocal called
        called = True
        return ""

    monkeypatch.setattr(web_tools, "_mcp_call", fake)
    out = await web_search("  ")
    assert not called
    assert "过短" in out


@pytest.mark.asyncio
async def test_web_search_error_degrades_to_string(monkeypatch):
    async def fake(*args, **kwargs):
        raise WebToolError("联网工具调用失败: boom")

    monkeypatch.setattr(web_tools, "_mcp_call", fake)
    assert await web_search("query") == "联网工具调用失败: boom"


@pytest.mark.asyncio
async def test_web_fetch_truncates(monkeypatch):
    seen: dict = {}

    async def fake(endpoint, tool, args, timeout):
        seen.update(endpoint=endpoint, tool=tool, args=args)
        return "x" * 100

    monkeypatch.setattr(web_tools, "_mcp_call", fake)
    out = await web_fetch("https://example.com/page", max_chars=50)
    assert out == "x" * 50 + "..."
    assert seen["tool"] == "web_fetch"
    assert seen["args"] == {"url": "https://example.com/page"}
    assert seen["endpoint"] == web_tools._MCP_FETCH_URL


@pytest.mark.asyncio
async def test_web_fetch_rejects_bad_urls_without_call(monkeypatch):
    called = False

    async def fake(*args, **kwargs):
        nonlocal called
        called = True
        return ""

    monkeypatch.setattr(web_tools, "_mcp_call", fake)
    bad_urls = [
        "",
        "ftp://a.com/file",
        "javascript:alert(1)",
        "example.com/no-scheme",
        "https://x.com/" + "a" * 2000,  # 超过 2000 字符上限
    ]
    for bad in bad_urls:
        out = await web_fetch(bad)
        assert "无效的 URL" in out, bad
    assert not called


@pytest.mark.asyncio
async def test_web_fetch_accepts_uppercase_scheme(monkeypatch):
    async def fake(*args, **kwargs):
        return "content"

    monkeypatch.setattr(web_tools, "_mcp_call", fake)
    assert await web_fetch("HTTPS://example.com") == "content"


@pytest.mark.asyncio
async def test_web_fetch_empty_content(monkeypatch):
    async def fake(*args, **kwargs):
        return "   "

    monkeypatch.setattr(web_tools, "_mcp_call", fake)
    assert "正文为空" in await web_fetch("https://example.com")


@pytest.mark.asyncio
async def test_web_fetch_error_degrades_to_string(monkeypatch):
    async def fake(*args, **kwargs):
        raise WebToolError("联网工具调用超时 (20 秒), 请基于已有知识继续。")

    monkeypatch.setattr(web_tools, "_mcp_call", fake)
    assert "超时" in await web_fetch("https://example.com")


# ---------------------------------------------------------------------------
# _mcp_call: key 缺失 / 超时 / ExceptionGroup 展开 / 取消透传
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mcp_call_missing_key_degrades(monkeypatch):
    monkeypatch.setattr(web_tools, "get_settings", lambda: _SettingsStub("  "))

    async def raw(*args, **kwargs):
        pytest.fail("key 未配置时不得发起连接")

    monkeypatch.setattr(web_tools, "_mcp_call_raw", raw)
    with pytest.raises(WebToolError) as ei:
        await web_tools._mcp_call("https://endpoint", "tool", {}, 1.0)
    assert "DASHSCOPE_MCP_API_KEY" in str(ei.value)


@pytest.mark.asyncio
async def test_mcp_call_unwraps_exception_group(monkeypatch):
    monkeypatch.setattr(web_tools, "get_settings", lambda: _SettingsStub("sk-test"))

    async def raw(*args, **kwargs):
        raise ExceptionGroup("unhandled errors in a TaskGroup", [ValueError("boom")])

    monkeypatch.setattr(web_tools, "_mcp_call_raw", raw)
    with pytest.raises(WebToolError) as ei:
        await web_tools._mcp_call("https://endpoint", "tool", {}, 1.0)
    assert "ValueError: boom" in str(ei.value)
    assert "ExceptionGroup" not in str(ei.value)


@pytest.mark.asyncio
async def test_mcp_call_timeout(monkeypatch):
    monkeypatch.setattr(web_tools, "get_settings", lambda: _SettingsStub("sk-test"))

    async def raw(*args, **kwargs):
        await asyncio.sleep(5)
        return "too late"

    monkeypatch.setattr(web_tools, "_mcp_call_raw", raw)
    with pytest.raises(WebToolError) as ei:
        await web_tools._mcp_call("https://endpoint", "tool", {}, 0.05)
    assert "超时" in str(ei.value)


@pytest.mark.asyncio
async def test_mcp_call_server_error_not_double_wrapped(monkeypatch):
    monkeypatch.setattr(web_tools, "get_settings", lambda: _SettingsStub("sk-test"))

    async def raw(*args, **kwargs):
        raise WebToolError("联网工具服务端报错: bad request")

    monkeypatch.setattr(web_tools, "_mcp_call_raw", raw)
    with pytest.raises(WebToolError) as ei:
        await web_tools._mcp_call("https://endpoint", "tool", {}, 1.0)
    assert str(ei.value) == "联网工具服务端报错: bad request"


@pytest.mark.asyncio
async def test_mcp_call_propagates_cancellation(monkeypatch):
    monkeypatch.setattr(web_tools, "get_settings", lambda: _SettingsStub("sk-test"))

    async def raw(*args, **kwargs):
        raise asyncio.CancelledError

    monkeypatch.setattr(web_tools, "_mcp_call_raw", raw)
    with pytest.raises(asyncio.CancelledError):
        await web_tools._mcp_call("https://endpoint", "tool", {}, 1.0)


@pytest.mark.asyncio
async def test_mcp_call_propagates_cancellation_group(monkeypatch):
    monkeypatch.setattr(web_tools, "get_settings", lambda: _SettingsStub("sk-test"))

    async def raw(*args, **kwargs):
        raise BaseExceptionGroup("cancel", [asyncio.CancelledError()])

    monkeypatch.setattr(web_tools, "_mcp_call_raw", raw)
    with pytest.raises(BaseExceptionGroup):
        await web_tools._mcp_call("https://endpoint", "tool", {}, 1.0)


def test_describe_exception_nested_group():
    exc = ExceptionGroup("outer", [ExceptionGroup("inner", [RuntimeError("net down")])])
    assert _describe_exception(exc) == "RuntimeError: net down"


def test_describe_exception_plain():
    assert _describe_exception(ValueError("bad value")) == "ValueError: bad value"


# ---------------------------------------------------------------------------
# register_web_tools: 注册矩阵与 handler 委托
# ---------------------------------------------------------------------------


def test_register_web_tools_with_search():
    runner = _make_runner()
    register_web_tools(runner, include_search=True)
    names = {t["function"]["name"] for t in runner._build_tool_definitions()}
    assert names == {"web_search", "web_fetch"}


def test_register_web_tools_fetch_only():
    runner = _make_runner()
    register_web_tools(runner, include_search=False)
    names = {t["function"]["name"] for t in runner._build_tool_definitions()}
    assert names == {"web_fetch"}


def test_register_web_tools_schemas_valid():
    runner = _make_runner()
    register_web_tools(runner, include_search=True)
    defs = {t["function"]["name"]: t["function"] for t in runner._build_tool_definitions()}
    assert defs["web_search"]["parameters"]["properties"]["query"]["maxLength"] == 500
    assert defs["web_fetch"]["parameters"]["properties"]["url"]["maxLength"] == 2000


@pytest.mark.asyncio
async def test_registered_handlers_delegate(monkeypatch):
    runner = _make_runner()
    register_web_tools(runner, include_search=True, fetch_max_chars=123)
    seen: dict = {}

    async def fake_search(query, **kwargs):
        seen["search"] = (query, kwargs)
        return "SEARCH_OK"

    async def fake_fetch(url, max_chars=8000):
        seen["fetch"] = (url, max_chars)
        return "FETCH_OK"

    monkeypatch.setattr(web_tools, "web_search", fake_search)
    monkeypatch.setattr(web_tools, "web_fetch", fake_fetch)

    out = await runner._handlers["web_search"](WebSearchParams(query="hello world"))
    assert out == "SEARCH_OK"
    assert seen["search"][0] == "hello world"

    out = await runner._handlers["web_fetch"](WebFetchParams(url="https://a.com"))
    assert out == "FETCH_OK"
    assert seen["fetch"] == ("https://a.com", 123)


def test_params_validation_bounds():
    with pytest.raises(ValueError):
        WebSearchParams(query="x")  # 少于 2 字符
    with pytest.raises(ValueError):
        WebFetchParams(url="https://a.com/" + "p" * 2000)  # 超过 2000 字符


# ---------------------------------------------------------------------------
# activity_key: 工具执行期间登记活动 (agent-activity 轮询端点读取)
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_activity():
    from app.services import agent_activity

    yield
    agent_activity._activity.clear()


@pytest.mark.asyncio
async def test_activity_tracked_during_handler(monkeypatch):
    from app.services import agent_activity

    key = "guided:test-draft"
    seen: dict = {}

    async def slow_search(query, **kwargs):
        seen["during_search"] = agent_activity.get_activity(key)
        return "ok"

    async def slow_fetch(url, max_chars=8000):
        seen["during_fetch"] = agent_activity.get_activity(key)
        return "ok"

    monkeypatch.setattr(web_tools, "web_search", slow_search)
    monkeypatch.setattr(web_tools, "web_fetch", slow_fetch)

    runner = _make_runner()
    register_web_tools(runner, include_search=True, activity_key=key)

    assert agent_activity.get_activity(key) is None
    await runner._handlers["web_search"](WebSearchParams(query="hello"))
    assert seen["during_search"] == "web_search"
    assert agent_activity.get_activity(key) is None  # 调用结束即清除

    await runner._handlers["web_fetch"](WebFetchParams(url="https://a.com"))
    assert seen["during_fetch"] == "web_fetch"
    assert agent_activity.get_activity(key) is None


@pytest.mark.asyncio
async def test_activity_cleared_on_handler_error(monkeypatch):
    from app.services import agent_activity

    key = "dispute:test-d"

    async def boom(query, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(web_tools, "web_search", boom)
    runner = _make_runner()
    register_web_tools(runner, include_search=True, activity_key=key)
    with pytest.raises(RuntimeError):
        await runner._handlers["web_search"](WebSearchParams(query="hello"))
    assert agent_activity.get_activity(key) is None


@pytest.mark.asyncio
async def test_no_activity_key_no_registry_writes(monkeypatch):
    from app.services import agent_activity

    async def ok_search(query, **kwargs):
        return "ok"

    monkeypatch.setattr(web_tools, "web_search", ok_search)
    runner = _make_runner()
    register_web_tools(runner, include_search=True)  # 不传 activity_key: handler 不被包装
    await runner._handlers["web_search"](WebSearchParams(query="hello"))
    assert agent_activity._activity == {}
