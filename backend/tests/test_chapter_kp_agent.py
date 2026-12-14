"""章节知识点生成 Agent 路径 (outline_service._run_chapter_kp_agent) 的纯 mock 测试。

不触 DB / 不跑真实 AI: resolve_ai_call 在模块级打桩, client 用 MagicMock,
web 工具的 MCP 传输层 (web_tools._mcp_call) 打桩。覆盖:
- 零工具直接 JSON 收尾 (工具面 / extra_body 无 enable_search / learner_context 注入)
- 依据校验: 编造 URL 被 completion_check 驳回, 检索后重交才通过; 驳回预算耗尽
  后终局 seen-URL 过滤兜底清空 (降级不失败)
- 非法 JSON 驳回后重跑
- 迭代耗尽 / 墙钟超时 -> AIResponseError (章节 failed + 重试按钮的上游语义)
"""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from app.services import outline_service, web_tools
from app.services.agent_runner import AgentRunner
from app.services.ai_call import AIResponseError
from app.services.model_resolver import ResolvedAICall

_CHAPTERS = [{"title": "第1章 Dora 入门", "description": "产品概述"}]


def _final_json(references: list[dict] | None = None) -> str:
    return json.dumps(
        {
            "knowledge_points": [
                {
                    "title": "Dora 数据集基础",
                    "description": "数据集概念",
                    "question_context": {
                        "core_concepts": ["数据集"],
                        "key_terms": ["Dora"],
                        "common_misconceptions": [],
                    },
                    "references": references or [],
                }
            ]
        },
        ensure_ascii=False,
    )


_LEARNER_CONTEXT = (
    "\n## Learner Context (from guided goal creation)\n"
    "<learner_context>\n- 内容必须以帆软 Dora 官方帮助文档为准\n</learner_context>\n"
)


def _mock_response(content="", tool_calls=None):
    resp = MagicMock()
    choice = MagicMock()
    message = MagicMock()
    message.content = content
    message.tool_calls = tool_calls
    message.reasoning_content = None
    choice.message = message
    resp.choices = [choice]
    resp.usage = MagicMock()
    resp.usage.total_tokens = 10
    return resp


def _mock_tool_call(call_id, func_name, func_args):
    tc = MagicMock()
    tc.id = call_id
    tc.function = MagicMock()
    tc.function.name = func_name
    tc.function.arguments = json.dumps(func_args, ensure_ascii=False)
    return tc


def _patch_resolver(monkeypatch, mock_client):
    async def fake_resolve(db, user_id, function_point, temperature):
        assert function_point == "outline_chapter_kps"
        return ResolvedAICall(client=mock_client, model="fake-model", temperature=temperature, enable_thinking=False)

    monkeypatch.setattr(outline_service, "resolve_ai_call", fake_resolve)


async def _generate(learner_context: str = _LEARNER_CONTEXT) -> list[dict]:
    return await outline_service.generate_chapter_kps(
        MagicMock(),  # db 只透传给已打桩的 resolve_ai_call, 不会触库
        uuid4(),
        "帆软 Dora 官方帮助文档学习",
        "fundamental",
        _CHAPTERS,
        0,
        learner_context=learner_context,
    )


@pytest.mark.asyncio
async def test_direct_json_no_tools(monkeypatch):
    """无需研究: 零工具调用直接 JSON 收尾; 工具面/extra_body/prompt 注入正确。"""
    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(return_value=_mock_response(content=_final_json()))
    _patch_resolver(monkeypatch, mock_client)

    kps = await _generate()

    assert mock_client.chat.completions.create.call_count == 1
    kwargs = mock_client.chat.completions.create.call_args_list[0][1]
    assert {t["function"]["name"] for t in kwargs["tools"]} == {"web_search", "web_fetch"}
    # 工具联网替代平台级搜索: extra_body 不带 enable_search
    assert "enable_search" not in kwargs["extra_body"]
    prompt = kwargs["messages"][0]["content"]
    assert "<learner_context>" in prompt
    assert "帆软 Dora 官方帮助文档" in prompt
    assert "Web Research & References" in prompt

    assert len(kps) == 1
    assert kps[0]["title"] == "Dora 数据集基础"
    assert kps[0]["references"] == []
    assert kps[0]["question_context"]["core_concepts"] == ["数据集"]


@pytest.mark.asyncio
async def test_fabricated_refs_rejected_then_grounded(monkeypatch):
    """依据校验驳回环: 编造链接被驳回并点名, 模型检索后重新提交才通过。"""

    async def fake_mcp(endpoint_url, tool_name, args, timeout):
        assert tool_name == "search_pro"
        return "1. Dora 数据集文档 - https://docs.example.com/dora/dataset 官方帮助文档"

    monkeypatch.setattr(web_tools, "_mcp_call", fake_mcp)

    mock_client = MagicMock()
    resp_tool = _mock_response(tool_calls=[_mock_tool_call("tc1", "web_search", {"query": "帆软 Dora 数据集"})])
    # 第一次收尾: 1 条已依据 + 1 条编造 -> 整体驳回
    resp_bad = _mock_response(
        content=_final_json(
            [
                {"url": "https://docs.example.com/dora/dataset", "note": "官方数据集文档"},
                {"url": "https://fabricated.example.com/never-seen", "note": "编造的链接"},
            ]
        )
    )
    # 驳回后模型重新收尾: 只保留工具结果中的链接
    resp_good = _mock_response(
        content=_final_json([{"url": "https://docs.example.com/dora/dataset", "note": "官方数据集文档"}])
    )
    mock_client.chat.completions.create = AsyncMock(side_effect=[resp_tool, resp_bad, resp_good])
    _patch_resolver(monkeypatch, mock_client)

    kps = await _generate()

    assert mock_client.chat.completions.create.call_count == 3
    third_kwargs = mock_client.chat.completions.create.call_args_list[2][1]
    correction = [m for m in third_kwargs["messages"] if m.get("role") == "user"]
    assert any("never appeared in any tool result" in m["content"] for m in correction)
    assert [r["url"] for r in kps[0]["references"]] == ["https://docs.example.com/dora/dataset"]


@pytest.mark.asyncio
async def test_stubborn_fabricated_refs_dropped_after_budget(monkeypatch):
    """模型坚持编造: 驳回预算(2 轮)耗尽后接受产物, 终局 seen-URL 过滤兜底清空。"""
    mock_client = MagicMock()
    resp_stubborn = _mock_response(
        content=_final_json([{"url": "https://hallucinated.example.com/doc", "note": "凭记忆写的"}])
    )
    mock_client.chat.completions.create = AsyncMock(return_value=resp_stubborn)
    _patch_resolver(monkeypatch, mock_client)

    kps = await _generate()  # 不抛异常 — 降级为无参考链接

    assert kps[0]["references"] == []
    # 迭代 1(驳回 1) + 迭代 2(驳回 2) + 迭代 3(预算耗尽, 接受产物) = 3 次调用
    assert mock_client.chat.completions.create.call_count == 3


@pytest.mark.asyncio
async def test_no_tools_means_no_references_even_if_claimed(monkeypatch):
    """模型没调任何工具却声称有链接: 驳回后仍无工具 -> 终局全滤。"""
    mock_client = MagicMock()
    resp_final = _mock_response(
        content=_final_json([{"url": "https://hallucinated.example.com/doc", "note": "凭记忆写的"}])
    )
    mock_client.chat.completions.create = AsyncMock(return_value=resp_final)
    _patch_resolver(monkeypatch, mock_client)

    kps = await _generate()
    assert kps[0]["references"] == []


@pytest.mark.asyncio
async def test_invalid_json_rejected_then_accepted(monkeypatch):
    """非 JSON 收尾被 completion_check 驳回, 缺陷回注后第二次解析成功。"""
    mock_client = MagicMock()
    resp_bad = _mock_response(content="这一章应该讲数据集和图表。")
    mock_client.chat.completions.create = AsyncMock(side_effect=[resp_bad, _mock_response(content=_final_json())])
    _patch_resolver(monkeypatch, mock_client)

    kps = await _generate()

    assert mock_client.chat.completions.create.call_count == 2
    second_kwargs = mock_client.chat.completions.create.call_args_list[1][1]
    correction = [m for m in second_kwargs["messages"] if m.get("role") == "user"]
    assert any("must be a single JSON object" in m["content"] for m in correction)
    assert kps[0]["title"] == "Dora 数据集基础"


@pytest.mark.asyncio
async def test_exhaustion_maps_to_ai_response_error(monkeypatch):
    """模型一直调工具耗尽迭代 -> AgentError -> AIResponseError。"""

    async def fake_mcp(endpoint_url, tool_name, args, timeout):
        return "搜索结果 https://a.example.com"

    monkeypatch.setattr(web_tools, "_mcp_call", fake_mcp)
    mock_client = MagicMock()

    def always_tool(*args, **kwargs):
        return _mock_response(tool_calls=[_mock_tool_call(f"tc-{uuid4()}", "web_search", {"query": "再搜一轮"})])

    mock_client.chat.completions.create = AsyncMock(side_effect=always_tool)
    _patch_resolver(monkeypatch, mock_client)

    with pytest.raises(AIResponseError):
        await _generate()


@pytest.mark.asyncio
async def test_wall_timeout_maps_to_ai_response_error(monkeypatch):
    """墙钟硬上限: MCP 耗时在 request_timeout 之外, asyncio.timeout 兜底。"""
    monkeypatch.setattr(outline_service, "_CHAPTER_KP_AGENT_WALL_TIMEOUT", 0.05)
    mock_client = MagicMock()

    async def slow_create(*args, **kwargs):
        await asyncio.sleep(0.3)
        return _mock_response(content=_final_json())

    mock_client.chat.completions.create = AsyncMock(side_effect=slow_create)
    _patch_resolver(monkeypatch, mock_client)

    with pytest.raises(AIResponseError):
        await _generate()


def test_blocking_timeout_budget_fits_wall_clock():
    """openai SDK 默认内部重试 2 次: 最坏 3 次阻塞超时也须落在墙钟硬上限内,
    否则墙钟先到, 章节以"生成超时"而非可重试的单请求失败收场。"""
    assert (
        3 * outline_service._CHAPTER_KP_AGENT_REQUEST_TIMEOUT_BLOCKING <= outline_service._CHAPTER_KP_AGENT_WALL_TIMEOUT
    )


@pytest.mark.asyncio
async def test_request_timeout_follows_call_mode(monkeypatch):
    """request_timeout 语义随调用模式分裂: 流式=块间空闲(短), 阻塞=单次完整生成总时限(长)。

    回归(生产 2026-10-15): enable_thinking=false 时 stream=False, 25s 套在阻塞
    调用上就是整个 completion 的总时限 — deep_dive 章节大 JSON 单次生成实测
    24~30s, 压线被掐, 一轮生成 4/5 章失败。
    """
    captured: dict = {}

    class _SpyRunner(AgentRunner):
        def __init__(self, **kwargs):
            captured.clear()
            captured.update(kwargs)
            super().__init__(**kwargs)

        async def run(self, **kwargs):
            # 短路真实循环: 本测试只关心构造参数
            result = MagicMock()
            result.final_text = _final_json()
            return result

    monkeypatch.setattr(outline_service, "AgentRunner", _SpyRunner)

    for thinking, expected in (
        (False, outline_service._CHAPTER_KP_AGENT_REQUEST_TIMEOUT_BLOCKING),
        (True, outline_service._CHAPTER_KP_AGENT_REQUEST_TIMEOUT_STREAM),
    ):

        async def fake_resolve(db, user_id, function_point, temperature, _thinking=thinking):
            return ResolvedAICall(
                client=MagicMock(), model="fake-model", temperature=temperature, enable_thinking=_thinking
            )

        monkeypatch.setattr(outline_service, "resolve_ai_call", fake_resolve)
        await _generate()
        assert captured["request_timeout"] == expected
        assert captured["stream"] is thinking
