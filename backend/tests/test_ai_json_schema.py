"""Exercise the real SDK's strict Schema serialization and response parsing without network calls."""

import json
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from app.schemas.easy_lesson import LessonOutline
from app.schemas.official_search import OfficialFilterDecision
from app.services import ai_call, material_grounding, model_resolver, script_generator
from app.services.ai_call import AIResponseError, call_ai_json_schema
from app.services.model_resolver import ResolvedAICall
from openai import AsyncOpenAI, BadRequestError
from pydantic import ValidationError


@pytest.fixture(autouse=True)
def isolate_material_context(monkeypatch):
    # These SDK tests deliberately use db=None; never open the shared async DB pool.
    monkeypatch.setattr(material_grounding, "load_context", AsyncMock(return_value=None))


def _outline():
    return {
        "overall_theme": "性能分析",
        "sections": [
            {"section_index": i, "title": f"第{i}节", "key_points": ["模型", "采集"], "target_chars": 875}
            for i in (1, 2)
        ],
    }


def _completion(content, *, refusal=None, finish_reason="stop"):
    return {
        "id": "test-completion",
        "object": "chat.completion",
        "created": 1,
        "model": "qwen3.8-flash",
        "choices": [
            {
                "index": 0,
                "finish_reason": finish_reason,
                "message": {"role": "assistant", "content": content, "refusal": refusal},
            }
        ],
    }


def _client(handler):
    return AsyncOpenAI(
        api_key="test",
        base_url="https://ai.example.test/v1",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("action,query", [("stop", None), ("rewrite", "MySQL 锁等待 排查")])
async def test_resource_filter_strict_schema_without_reason(monkeypatch, action, query):
    requests = []
    decision = {"selected_ids": ["r1-2"], "next_action": action, "next_query": query}

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=_completion(json.dumps(decision)))

    async with _client(handler) as client:
        monkeypatch.setattr(
            model_resolver,
            "resolve_ai_call",
            AsyncMock(return_value=ResolvedAICall(client, "qwen3.8-flash", 0.2, False)),
        )
        result = await ai_call.resolve_and_call_ai_json_schema(
            db=None,
            user_id=None,
            function_point="resource_filter",
            messages=[{"role": "user", "content": "筛选资料"}],
            schema=OfficialFilterDecision,
            temperature=0.2,
        )

    assert result.model_dump() == decision
    assert len(requests) == 1
    response_format = requests[0]["response_format"]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["strict"] is True
    schema = response_format["json_schema"]["schema"]
    assert schema["additionalProperties"] is False
    assert set(schema["properties"]) == set(schema["required"]) == set(decision)


def test_resource_filter_accepts_legacy_checkpoint_without_returning_reason():
    decision = OfficialFilterDecision.model_validate(
        {"selected_ids": ["r1-1"], "next_action": "rewrite", "next_query": " MySQL 锁等待 ", "reason": "旧理由" * 200}
    )
    assert decision.next_query == "MySQL 锁等待"
    assert "reason" not in decision.model_dump()


@pytest.mark.parametrize(
    "changes",
    [
        {"selected_ids": ["r1-1", "r1-1"]},
        {"next_action": "rewrite"},
        {"next_action": "rewrite", "next_query": "   "},
        {"next_action": "rewrite", "next_query": "MySQL\n锁等待"},
        {"next_query": "MySQL 锁等待"},
        {"next_action": "continue"},
    ],
)
def test_resource_filter_rejects_invalid_decisions(changes):
    with pytest.raises(ValidationError):
        OfficialFilterDecision.model_validate(
            {"selected_ids": ["r1-1"], "next_action": "stop", "next_query": None} | changes
        )


@pytest.mark.asyncio
async def test_outline_sends_strict_nested_schema_with_exact_section_count(monkeypatch):
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=_completion(json.dumps(_outline())))

    async with _client(handler) as client:
        resolved = ResolvedAICall(client, "qwen3.8-flash", 0.6, False, "PROFILE_MARKER")
        resolver = AsyncMock(return_value=resolved)
        monkeypatch.setattr(model_resolver, "resolve_ai_call", resolver)
        user_id = uuid4()
        result = await script_generator._generate_outline(
            db=None,
            user_id=user_id,
            domain="Linux",
            kps=[script_generator.LessonKp(id=uuid4(), title="性能分析", description="描述", mastery="unknown")],
            target_word_count=1750,
            max_word_count=2333,
            num_sections=2,
            learner_block="LEARNER_MARKER",
            snapshot_block="SNAPSHOT_MARKER",
            enable_search=True,
            enable_thinking=True,
        )

    assert isinstance(result, LessonOutline)
    assert len(result.sections) == 2
    assert len(requests) == 1
    body = requests[0]
    assert body["model"] == "qwen3.8-flash"
    assert body["enable_thinking"] is True  # reservation overrides the function-point default
    assert body["enable_search"] is True
    assert body["temperature"] == 0.6  # model configuration overrides caller temperature
    assert "max_tokens" not in body and "max_completion_tokens" not in body
    prompt = body["messages"][0]["content"]
    assert all(marker in prompt for marker in ("PROFILE_MARKER", "LEARNER_MARKER", "SNAPSHOT_MARKER"))
    assert "exactly **2 sections**" in prompt
    assert "Core Concept 2" not in prompt
    response_format = body["response_format"]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["strict"] is True
    schema = response_format["json_schema"]["schema"]
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"overall_theme", "sections"}
    assert schema["properties"]["sections"]["minItems"] == 2
    assert schema["properties"]["sections"]["maxItems"] == 2
    section = schema["$defs"]["SectionBrief"]
    assert section["additionalProperties"] is False
    assert set(section["required"]) == {"section_index", "title", "key_points", "target_chars"}
    assert LessonOutline.model_json_schema()["properties"]["sections"].get("minItems") is None
    resolver.assert_awaited_once_with(db=None, user_id=user_id, function_point="easy_lesson_outline", temperature=0.7)


@pytest.mark.asyncio
@pytest.mark.parametrize("thinking_override,expected", [(None, True), (False, False)])
async def test_schema_resolver_preserves_default_and_explicit_thinking(monkeypatch, thinking_override, expected):
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=_completion(json.dumps(_outline())))

    async with _client(handler) as client:
        monkeypatch.setattr(
            model_resolver,
            "resolve_ai_call",
            AsyncMock(return_value=ResolvedAICall(client, "qwen3.8-flash", 0.7, True)),
        )
        await ai_call.resolve_and_call_ai_json_schema(
            db=None,
            user_id=None,
            function_point="easy_lesson_outline",
            messages=[{"role": "user", "content": "生成大纲"}],
            schema=LessonOutline,
            enable_thinking=thinking_override,
        )
    assert requests[0]["enable_thinking"] is expected
    assert "enable_search" not in requests[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response,error",
    [
        (_completion(json.dumps({"overall": "错误字段", "sections": []})), "未通过校验"),
        (_completion(json.dumps([_outline()])), "未通过校验"),
        (_completion("not json"), "未通过校验"),
        (_completion(None), "空内容"),
        (_completion(None, refusal="refused"), "拒绝"),
        (_completion('{"sections":', finish_reason="length"), "截断"),
        (_completion(None, finish_reason="content_filter"), "过滤"),
        ({**_completion(None), "choices": []}, "空候选"),
    ],
)
async def test_schema_rejects_invalid_or_incomplete_responses_without_fallback(response, error):
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=response)

    async with _client(handler) as client:
        with pytest.raises(AIResponseError, match=error):
            await call_ai_json_schema(client, "qwen3.8-flash", [], LessonOutline)
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_unsupported_schema_model_surfaces_error_without_downgrade():
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx.Response(400, json={"error": {"message": "json_schema unsupported", "type": "invalid_request"}})

    async with _client(handler) as client:
        with pytest.raises(BadRequestError, match="json_schema unsupported"):
            await call_ai_json_schema(client, "unsupported-model", [], LessonOutline)
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_outline_rejects_wrong_section_count_even_if_provider_ignores_schema(monkeypatch):
    async def resolve(**kwargs):
        # The provider may return valid JSON that violates the requested array length.
        return await call_ai_json_schema(client, "qwen3.8-flash", kwargs["messages"], kwargs["schema"])

    wrong = _outline()
    wrong["sections"].pop()
    async with _client(lambda _: httpx.Response(200, json=_completion(json.dumps(wrong)))) as client:
        monkeypatch.setattr(script_generator, "resolve_and_call_ai_json_schema", resolve)
        with pytest.raises(AIResponseError, match="未通过校验"):
            await script_generator._generate_outline(
                db=None,
                user_id=uuid4(),
                domain="Linux",
                kps=[script_generator.LessonKp(id=uuid4(), title="性能", description="", mastery="unknown")],
                target_word_count=1750,
                num_sections=2,
            )
