"""Read-only evidence gathering and strict, independently reviewed debate output."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from app.schemas.debate import DebateSource, DebateTopic
from app.services import debate_preparation as preparation
from app.services.agent_runner import AgentBudgetExceededError, AgentError, AgentResult
from app.services.ai_call import AIResponseError
from openai import AsyncOpenAI, BadRequestError
from pydantic import BaseModel

pytestmark = pytest.mark.asyncio


@pytest.fixture
def pipeline(monkeypatch):
    kp = str(uuid4())
    context = {
        "goal": "条件概率",
        "knowledge_points": [{"id": kp, "title": "信息更新"}],
        "preferences": "private preference",
        "learning_snapshot": "private history",
    }
    candidate = DebateTopic(
        suitable=True,
        title="出行应优先依据预报吗？",
        context="预报与本地观察不一致时，选择主要依据。",
        pro_position="优先依据预报",
        con_position="优先依据本地观察",
        boundaries=["讨论主要依据"],
        kp_ids=[kp],
    )
    state = SimpleNamespace(
        db=SimpleNamespace(commit=AsyncMock()),
        context=context,
        candidate=candidate,
        fetch=None,
        fetched_text="Read primary source",
        research_error=None,
        handlers={},
        runner_kwargs={},
        run_kwargs={},
        author_requests=[],
        candidates=[],
        review_calls=[],
    )
    monkeypatch.setattr(
        preparation,
        "get_settings",
        lambda: SimpleNamespace(debate_prepare_web_calls=1, debate_prepare_iterations=6, debate_prepare_timeout=10),
    )
    monkeypatch.setattr(preparation, "configure_agent", AsyncMock(return_value=None))
    monkeypatch.setattr(preparation, "review_output", AsyncMock(return_value=[]))

    class Url(BaseModel):
        url: str

    def web_tools(runner, *, register_fn, **_kwargs):
        async def fetch(_args):
            return state.fetched_text

        register_fn("web_fetch", "fetch", Url, fetch)

    class Runner:
        def __init__(self, **kwargs):
            state.runner_kwargs = kwargs

        def register_tool(self, name, _description, _schema, handler):
            state.handlers[name] = handler

        async def run(self, **kwargs):
            state.run_kwargs = kwargs
            assert "submit_result" not in state.handlers
            assert state.db.commit.await_count >= 1
            if state.fetch:
                text = await state.handlers["web_fetch"](Url(url=state.fetch))
                state.runner_kwargs["tool_observer"]("web_fetch", {"url": state.fetch}, text)
            if state.research_error:
                raise state.research_error
            return AgentResult(final_text="Research notes, never a published topic.", iterations=1)

    async def author(**kwargs):
        state.author_requests.append(kwargs)
        index = len(state.author_requests) - 1
        return state.candidates[index] if state.candidates else state.candidate

    async def review(_db, _user, context):
        state.review_calls.append(context)
        return SimpleNamespace(approved=True, issues=[])

    monkeypatch.setattr(preparation, "AgentRunner", Runner)
    monkeypatch.setattr(preparation, "register_web_tools", web_tools)
    monkeypatch.setattr(preparation, "call_ai_json_schema", author)
    state.resolved = SimpleNamespace(
        client=SimpleNamespace(with_options=lambda **_kw: state.client),
        model="test-model",
        enable_thinking=False,
        temperature=0.4,
        user_profile_block="profile",
    )
    state.client = object()
    monkeypatch.setattr(preparation, "resolve_ai_call", AsyncMock(return_value=state.resolved))
    state.review = review
    return state


async def run(state):
    return await preparation.prepare(state.db, uuid4(), state.context, None, review=state.review)


async def test_research_is_read_only_and_final_candidate_uses_schema(pipeline):
    result = await run(pipeline)
    assert result == pipeline.candidate
    assert pipeline.run_kwargs["max_iterations"] == 3
    assert issubclass(pipeline.author_requests[0]["schema"], DebateTopic)
    assert pipeline.author_requests[0]["client"] is pipeline.client
    assert pipeline.db.commit.await_count == 2
    assert len(pipeline.review_calls) == 1
    assert "private" not in str(pipeline.review_calls)


@pytest.mark.parametrize("approved_on", [1, 2, 3, None])
async def test_revisions_reuse_research_and_stop_after_three_reviews(pipeline, approved_on):
    pipeline.fetch = "https://example.com/read"
    pipeline.candidate.sources = [DebateSource(url=pipeline.fetch, title="Primary source", fact="Read fact")]
    calls = []

    async def review(*_args):
        calls.append(1)
        ok = len(calls) == approved_on
        return SimpleNamespace(approved=ok, issues=[] if ok else ["Reframe the factual quiz as a decision."])

    pipeline.review = review
    result = await run(pipeline)
    assert len(calls) == (approved_on or 3)
    assert result.suitable is (approved_on is not None)
    assert len(pipeline.author_requests) == len(calls)
    for request in pipeline.author_requests:
        assert pipeline.fetch in str(request["messages"])
    if len(calls) > 1:
        assert "Reframe the factual quiz" in str(pipeline.author_requests[-1]["messages"])


async def test_custom_title_and_boundaries_are_checked_before_review(pipeline):
    pipeline.context["custom_title"] = pipeline.candidate.title
    pipeline.candidates = [
        pipeline.candidate.model_copy(update={"title": "改写的标题"}),
        pipeline.candidate.model_copy(update={"boundaries": []}),
        pipeline.candidate,
    ]
    result = await run(pipeline)
    assert result.title == pipeline.context["custom_title"]
    assert len(pipeline.author_requests) == 3 and len(pipeline.review_calls) == 1


@pytest.mark.parametrize("failed_fetch", [True, False])
async def test_unread_or_failed_sources_cannot_be_published(pipeline, failed_fetch):
    url = "https://example.com/not-read"
    pipeline.candidate.sources = [DebateSource(url=url, title="资料", fact="未经读取的主张")]
    if failed_fetch:
        pipeline.fetch = url
        pipeline.fetched_text = "联网工具调用失败: HTTP 500"
    result = await run(pipeline)
    assert not result.suitable
    assert not pipeline.review_calls and len(pipeline.author_requests) == 3


async def test_foreign_knowledge_point_is_not_accepted(pipeline):
    pipeline.candidate.kp_ids = [uuid4()]
    result = await run(pipeline)
    assert not result.suitable and not pipeline.review_calls


@pytest.mark.parametrize("error", [AgentError("Transport failed"), TimeoutError("Research timeout")])
async def test_transport_and_timeout_failures_propagate_without_publishing(pipeline, error):
    pipeline.research_error = error
    with pytest.raises(type(error)):
        await run(pipeline)
    assert not pipeline.author_requests and not pipeline.review_calls


async def test_research_turn_budget_can_finish_with_observed_evidence(pipeline):
    pipeline.fetch = "https://example.com/read"
    pipeline.research_error = AgentBudgetExceededError("Research ended")
    pipeline.candidate.sources = [DebateSource(url=pipeline.fetch, title="资料", fact="已读事实")]
    assert (await run(pipeline)).suitable
    assert pipeline.fetch in str(pipeline.author_requests[0]["messages"])


async def test_material_receipt_and_independent_fidelity_review_are_preserved(monkeypatch, pipeline):
    ref = "material:1:block"
    evidence = SimpleNamespace(
        restricted=False,
        observed={ref},
        blocks={ref: {"reference": ref, "text": "Exact read evidence"}},
        prompt=lambda: "Saved material policy",
    )
    monkeypatch.setattr(preparation, "configure_agent", AsyncMock(return_value=evidence))
    fidelity = AsyncMock(side_effect=[["Resolve the contradictory statement."], []])
    monkeypatch.setattr(preparation, "review_output", fidelity)
    pipeline.candidate.sources = [DebateSource(material_reference=ref, title="资料", fact="已读内容")]
    assert (await run(pipeline)).suitable
    assert fidelity.await_count == 2 and len(pipeline.review_calls) == 2
    assert "Exact read evidence" in str(pipeline.author_requests[0]["messages"])


@pytest.mark.parametrize("invalid", ["encoded_array", "missing_field", "http_failure", None])
async def test_real_sdk_uses_strict_schema_without_tools_or_format_fallback(monkeypatch, pipeline, invalid):
    from app.services.ai_call import call_ai_json_schema

    requests = []

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if invalid == "http_failure":
            return httpx.Response(
                400, json={"error": {"message": "Unsupported schema", "type": "invalid_request_error"}}
            )
        value = pipeline.candidate.model_dump(mode="json")
        if invalid == "encoded_array":
            value["boundaries"] = json.dumps(value["boundaries"])
        if invalid == "missing_field":
            value.pop("suitable")
        return httpx.Response(
            200,
            json={
                "id": "completion",
                "object": "chat.completion",
                "created": 0,
                "model": "test-model",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": json.dumps(value)},
                    }
                ],
            },
        )

    monkeypatch.setattr(preparation, "call_ai_json_schema", call_ai_json_schema)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http_client:
        pipeline.resolved.client = AsyncOpenAI(
            api_key="offline-test", base_url="https://test.invalid/v1", http_client=http_client
        )
        if invalid:
            with pytest.raises(BadRequestError if invalid == "http_failure" else AIResponseError):
                await run(pipeline)
        else:
            assert (await run(pipeline)).suitable
    assert len(requests) == 1
    request = requests[0]
    assert "tools" not in request
    assert request["response_format"]["type"] == "json_schema"
    contract = request["response_format"]["json_schema"]
    assert contract["strict"] is True
    assert {"title", "suitable", "boundaries", "kp_ids"}.issubset(contract["schema"]["required"])
