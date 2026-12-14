"""知识卡 Agent 的工具完工协议：禁止正文绕过、错误纠正、草稿原子性及来源校验。"""

import json
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from app.models.knowledge_point import KnowledgePoint
from app.services import knowledge_card, web_tools
from app.services.ai_call import AIResponseError
from app.services.card_diagram_tools import CARD_TOOL_NAMES
from app.services.knowledge_card import curated_urls_of, strip_ungrounded_urls
from app.services.model_resolver import ResolvedAICall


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
        assert function_point == "knowledge_card_generation"
        assert temperature == 0.4
        return ResolvedAICall(client=mock_client, model="fake-model", temperature=temperature, enable_thinking=False)

    monkeypatch.setattr(knowledge_card, "resolve_ai_call", fake_resolve)


async def _generate(curated_urls: set[str] | None = None):
    return await knowledge_card._run_card_agent(
        MagicMock(),  # db 只透传给已打桩的 resolve_ai_call, 不会触库
        uuid4(),
        "system prompt",
        curated_urls=curated_urls or set(),
    )


def _overview(text="一句话定义", **extra):
    return _mock_tool_call("overview", "set_card_overview", {"one_liner": text, "explanation": "简短解释", **extra})


@pytest.mark.asyncio
async def test_tool_draft_required_and_registered(monkeypatch):
    client = MagicMock()
    client.chat.completions.create = AsyncMock(
        side_effect=[_mock_response(tool_calls=[_overview()]), _mock_response(content="已完成")]
    )
    _patch_resolver(monkeypatch, client)
    card = await _generate()
    assert card.version == 2
    assert card.one_liner == "一句话定义"
    kwargs = client.chat.completions.create.call_args_list[0].kwargs
    assert {t["function"]["name"] for t in kwargs["tools"]} == CARD_TOOL_NAMES | {"web_search", "web_fetch"}
    assert not kwargs["extra_body"].get("enable_search", False)


@pytest.mark.asyncio
async def test_final_json_is_not_a_substitute_for_tools(monkeypatch):
    client = MagicMock()
    client.chat.completions.create = AsyncMock(return_value=_mock_response(content='{"one_liner":"伪造正文"}'))
    _patch_resolver(monkeypatch, client)
    with pytest.raises(AIResponseError):
        await _generate()
    assert client.chat.completions.create.call_count == 5


@pytest.mark.asyncio
async def test_invalid_tool_then_correction(monkeypatch):
    client = MagicMock()
    client.chat.completions.create = AsyncMock(
        side_effect=[
            _mock_response(tool_calls=[_mock_tool_call("bad", "set_card_overview", {"one_liner": ""})]),
            _mock_response(tool_calls=[_overview()]),
            _mock_response(content="完成"),
        ]
    )
    _patch_resolver(monkeypatch, client)
    assert (await _generate()).version == 2


@pytest.mark.asyncio
async def test_uncorrected_tool_error_cannot_commit(monkeypatch):
    client = MagicMock()
    client.chat.completions.create = AsyncMock(
        side_effect=[
            _mock_response(
                tool_calls=[_overview(), _mock_tool_call("bad", "add_steps", {"title": "无效", "steps": []})]
            ),
            _mock_response(content="完成"),
        ]
    )
    _patch_resolver(monkeypatch, client)
    with pytest.raises(AIResponseError):
        await _generate()


@pytest.mark.asyncio
async def test_curated_url_passes_and_unknown_url_removed(monkeypatch):
    url = "https://docs.example.com/guide"
    client = MagicMock()
    client.chat.completions.create = AsyncMock(
        side_effect=[_mock_response(tool_calls=[_overview(explanation=f"解释 {url}")]), _mock_response(content="完成")]
    )
    _patch_resolver(monkeypatch, client)
    assert url in (await _generate(curated_urls={url})).sections[0].body_markdown

    client.chat.completions.create = AsyncMock(
        side_effect=[
            _mock_response(tool_calls=[_overview(explanation=f"解释 {url}")]),
            *[_mock_response(content="完成") for _ in range(5)],
        ]
    )
    assert url not in json.dumps((await _generate()).model_dump())


@pytest.mark.asyncio
async def test_web_search_grounds_hidden_detail_url(monkeypatch):
    url = "https://docs.example.com/guide"

    async def fake_mcp(*args):
        return f"官方资料 {url}"

    monkeypatch.setattr(web_tools, "_mcp_call", fake_mcp)
    client = MagicMock()
    client.chat.completions.create = AsyncMock(
        side_effect=[
            _mock_response(tool_calls=[_overview(), _mock_tool_call("search", "web_search", {"query": "官方资料"})]),
            _mock_response(
                tool_calls=[
                    _mock_tool_call(
                        "steps",
                        "add_steps",
                        {
                            "title": "步骤",
                            "steps": [
                                {"label": "一", "summary": "先做", "detail": url},
                                {"label": "二", "summary": "再做"},
                            ],
                        },
                    )
                ]
            ),
            _mock_response(content="完成"),
        ]
    )
    _patch_resolver(monkeypatch, client)
    assert (await _generate()).diagram.steps[0].detail == url


# --- strip_ungrounded_urls / curated_urls_of 纯函数 ---


def test_strip_keeps_grounded_urls():
    seen = {"https://a.example.com/1"}
    text = "见 [官方文档](https://a.example.com/1) 与裸链 https://a.example.com/1 即可。"
    assert strip_ungrounded_urls(text, seen) == text


def test_strip_markdown_link_degrades_to_text():
    text = "见 [官方文档](https://fake.example.com) 了解详情。"
    assert strip_ungrounded_urls(text, set()) == "见 官方文档 了解详情。"


def test_strip_bare_url_and_empty_bullet_line():
    text = "正文保留。\n- https://fake.example.com/doc\n- https://ok.example.com/doc\n\n结尾。"
    out = strip_ungrounded_urls(text, {"https://ok.example.com/doc"})
    assert "fake.example.com" not in out
    assert "- https://ok.example.com/doc" in out
    assert "正文保留。" in out and "结尾。" in out
    # 剥空后的裸 bullet 行被丢弃, 空行保留
    assert "\n\n" in out
    assert "- \n" not in out


def test_strip_empty_and_noop():
    assert strip_ungrounded_urls("", set()) == ""
    assert strip_ungrounded_urls("无链接文本", set()) == "无链接文本"


def test_curated_urls_of():
    kp = KnowledgePoint(
        reference_links=[
            {"url": "https://a.example.com", "note": "n1"},
            {"url": " https://b.example.com ", "note": "n2"},
            {"note": "缺 url 丢弃"},
        ]
    )
    assert curated_urls_of(kp) == {"https://a.example.com", "https://b.example.com"}
    assert curated_urls_of(KnowledgePoint(reference_links=None)) == set()


@pytest.mark.asyncio
async def test_shared_research_budget_removes_tools_and_blocks_batch_overflow(monkeypatch):
    calls = []

    async def fake_mcp(*args):
        calls.append(args[1])
        return "已找到资料 https://docs.example.com/guide"

    monkeypatch.setattr(web_tools, "_mcp_call", fake_mcp)
    client = MagicMock()
    network = [
        _mock_tool_call(
            str(i),
            "web_search" if i % 2 == 0 else "web_fetch",
            {"query": "官方资料"} if i % 2 == 0 else {"url": "https://docs.example.com/guide"},
        )
        for i in range(7)
    ]
    client.chat.completions.create = AsyncMock(
        side_effect=[
            _mock_response(tool_calls=network),
            _mock_response(tool_calls=[_overview()]),
            _mock_response(content="完成"),
        ]
    )
    _patch_resolver(monkeypatch, client)
    assert (await _generate()).version == 2
    assert len(calls) == 5
    after = client.chat.completions.create.call_args_list[1].kwargs
    assert {tool["function"]["name"] for tool in after["tools"]} == CARD_TOOL_NAMES
    assert not after["extra_body"].get("enable_search", False)


def _long_steps_call():
    return _mock_tool_call(
        "steps",
        "add_steps",
        {
            "title": "流程",
            "steps": [{"label": f"步骤{i}" * 6, "summary": "简" * 60, "detail": "详" * 180} for i in range(6)],
        },
    )


@pytest.mark.asyncio
async def test_soft_length_allowed_after_two_correction_opportunities(monkeypatch):
    client = MagicMock()
    client.chat.completions.create = AsyncMock(
        side_effect=[
            _mock_response(tool_calls=[_overview(), _long_steps_call()]),
            _mock_response(content="完成"),
            _mock_response(tool_calls=[_overview()]),
            _mock_response(content="完成"),
            _mock_response(tool_calls=[_long_steps_call()]),
            _mock_response(content="完成"),
        ]
    )
    _patch_resolver(monkeypatch, client)
    card = await _generate()
    brief, total = card.text_lengths()
    assert 420 < brief <= 840
    assert 1400 < total <= 2800
    assert card.diagram.steps[0].detail == "详" * 180
    assert client.chat.completions.create.call_count == 6


@pytest.mark.asyncio
async def test_safety_limit_is_never_waived(monkeypatch):
    client = MagicMock()
    graph = _mock_tool_call(
        "groups",
        "add_groups",
        {
            "title": "分组",
            "groups": [
                {
                    "label": str(i),
                    "items": [{"label": "条目", "summary": "简" * 60, "detail": "详" * 180} for _ in range(5)],
                }
                for i in range(4)
            ],
        },
    )
    client.chat.completions.create = AsyncMock(
        side_effect=[
            _mock_response(tool_calls=[_overview(), graph]),
            *[_mock_response(content="完成") for _ in range(5)],
        ]
    )
    _patch_resolver(monkeypatch, client)
    with pytest.raises(AIResponseError, match="安全上限"):
        await _generate()


@pytest.mark.asyncio
async def test_last_turn_valid_draft_commits_without_extra_silence(monkeypatch):
    monkeypatch.setattr(knowledge_card, "_CARD_AGENT_MAX_ITERATIONS", 1)
    client = MagicMock()
    client.chat.completions.create = AsyncMock(return_value=_mock_response(tool_calls=[_overview()]))
    _patch_resolver(monkeypatch, client)
    assert (await _generate()).one_liner == "一句话定义"
    assert client.chat.completions.create.call_count == 1
