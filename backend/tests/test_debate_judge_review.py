"""Judge revisions have two fact reviews across tools/fallback, with strict provenance."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from app.schemas.debate import DebateJudgment
from app.services import debate_ai, material_grounding
from app.services.agent_runner import AgentBudgetExceededError, AgentResult
from app.services.ai_call import AIResponseError
from app.services.web_evidence import with_web_sources
from fastapi import HTTPException
from openai import AsyncOpenAI

from tests.test_web_evidence_units import source

pytestmark = pytest.mark.asyncio


@pytest.fixture
def judge_case(monkeypatch):
    web = source()
    message = str(uuid4())
    state = SimpleNamespace(
        requests=[],
        context={
            "topic": with_web_sources({}, [web]),
            "recent_messages": [{"id": message, "side": "pro", "content": "论据"}],
        },
        candidates=[
            DebateJudgment(impact=1, reason="首次点评", evidence_message_ids=[message]),
            DebateJudgment(impact=2, reason="修订点评", evidence_message_ids=[message]),
        ],
        review=AsyncMock(side_effect=[["需要修正事实"], ["仍有争议"]]),
        settings=SimpleNamespace(debate_judge_web_calls=0, debate_judge_timeout=10, debate_judge_iterations=4),
    )
    monkeypatch.setattr(debate_ai, "get_settings", lambda: state.settings)
    monkeypatch.setattr(material_grounding, "load_context", AsyncMock(return_value=None))
    monkeypatch.setattr(material_grounding, "review_output", state.review)

    def respond(request):
        state.requests.append(json.loads(request.content))
        assert len(state.requests) <= 2, "A third authoring/review round must not be requested"
        return httpx.Response(
            200,
            json={
                "id": f"completion-{len(state.requests)}",
                "object": "chat.completion",
                "created": 0,
                "model": "test",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": f"call-{len(state.requests)}",
                                    "type": "function",
                                    "function": {
                                        "name": "submit_judgment",
                                        "arguments": state.candidates[len(state.requests) - 1].model_dump_json(),
                                    },
                                }
                            ],
                        },
                    }
                ],
            },
        )

    state.transport = httpx.MockTransport(respond)
    return state


async def run_sdk(monkeypatch, state):
    async with httpx.AsyncClient(transport=state.transport) as http_client:
        client = AsyncOpenAI(api_key="offline-test", base_url="https://test.invalid/v1", http_client=http_client)
        monkeypatch.setattr(
            debate_ai,
            "resolve_ai_call",
            AsyncMock(
                return_value=SimpleNamespace(
                    client=client, model="test", enable_thinking=False, temperature=0.15, user_profile_block=""
                )
            ),
        )
        return await debate_ai.judge(None, uuid4(), state.context)


@pytest.mark.parametrize(
    "reviews",
    [
        [[]],
        [["首次未通过"], []],
        [["首次未通过"], ["第二次未通过"]],
        [TimeoutError(), ["第二次未通过"]],
        [["首次未通过"], TimeoutError()],
        [["首次未通过"], AIResponseError("Review format invalid")],
    ],
)
async def test_native_agent_accepts_second_score_without_third_or_post_completion_audit(
    monkeypatch, judge_case, reviews
):
    judge_case.review.side_effect = reviews
    result = await run_sdk(monkeypatch, judge_case)
    assert result.model_dump() == judge_case.candidates[len(reviews) - 1].model_dump()
    assert judge_case.review.await_count == len(reviews)
    assert len(judge_case.requests) == len(reviews)
    assert result._web_evidence == (source(),)
    if len(reviews) == 2:
        assert (
            "需要" in str(judge_case.requests[1])
            or "未通过" in str(judge_case.requests[1])
            or "未完成" in str(judge_case.requests[1])
        )


async def test_stage_timeout_during_second_review_keeps_validated_second_score(monkeypatch, judge_case):
    judge_case.settings.debate_judge_timeout = 0.3

    async def audit(*_args, **_kwargs):
        if judge_case.review.await_count == 1:
            return ["请修订一次"]
        await asyncio.Event().wait()

    judge_case.review.side_effect = audit
    result = await run_sdk(monkeypatch, judge_case)
    assert result.model_dump() == judge_case.candidates[1].model_dump()
    assert judge_case.review.await_count == len(judge_case.requests) == 2


async def test_external_cancellation_is_not_fact_review_failure(monkeypatch, judge_case):
    judge_case.review.side_effect = [["首次未通过"], asyncio.CancelledError()]
    with pytest.raises(asyncio.CancelledError):
        await run_sdk(monkeypatch, judge_case)
    assert judge_case.review.await_count == 2


@pytest.mark.parametrize("second", [["仍有争议"], TimeoutError()])
async def test_fallback_has_one_correction_and_two_reviews_including_timeout(monkeypatch, judge_case, second):
    judge_case.review.side_effect = [["首次审查未通过"], second]
    conclusions = []

    class Runner:
        def __init__(self, **_kwargs):
            pass

        def register_tool(self, *_args):
            pass

        def bind_evidence(self, *_args, **_kwargs):
            pass

        async def run(self, **_kwargs):
            raise AgentBudgetExceededError("准备完成")

    async def conclude(**kwargs):
        conclusions.append(kwargs)
        return judge_case.candidates[len(conclusions) - 1]

    monkeypatch.setattr(debate_ai, "AgentRunner", Runner)
    monkeypatch.setattr(debate_ai, "call_ai_json", conclude)
    result = await run_sdk(monkeypatch, judge_case)
    assert result.impact == 2
    assert len(conclusions) == judge_case.review.await_count == 2
    assert "首次审查未通过" in str(conclusions[1]["messages"])


@pytest.mark.parametrize("fallback", [False, True])
async def test_review_limit_spans_tool_submission_and_final_fallback_and_preserves_hard_guards(
    monkeypatch, judge_case, fallback
):
    from app.schemas.debate import DebateSource, DebateVerification

    events = []

    class Runner:
        def __init__(self, **_kwargs):
            self.handlers = {}

        def register_tool(self, name, _description, _params, handler):
            self.handlers[name] = handler

        def bind_evidence(self, _prompt, check, **_kwargs):
            self.check = check

        async def run(self, **_kwargs):
            submit = self.handlers["submit_judgment"]
            # Provider failures do not count as failed fact-review verdicts.
            judge_case.review.side_effect = [HTTPException(409, "服务已取消"), ["首次未通过"], ["第二次未通过"]]
            with pytest.raises(HTTPException):
                await submit(judge_case.candidates[0])
            with pytest.raises(ValueError, match="修改后重新提交一次"):
                await submit(judge_case.candidates[0])
            for changed in (
                {"evidence_message_ids": [uuid4()]},
                {
                    "verification": DebateVerification(
                        verdict="supported",
                        findings="未读来源",
                        sources=[DebateSource(url="https://example.com/not-read", title="来源", fact="事实")],
                    )
                },
                {
                    "verification": DebateVerification(
                        verdict="supported",
                        findings="伪造材料",
                        sources=[DebateSource(material_reference="fabricated", title="来源", fact="事实")],
                    )
                },
            ):
                with pytest.raises(ValueError):
                    await submit(judge_case.candidates[1].model_copy(update=changed))
            assert judge_case.review.await_count == 2  # Invalid references never consume an audit.
            if fallback:
                raise AgentBudgetExceededError("研究预算结束")
            await submit(judge_case.candidates[1])
            assert await self.check("") is None  # configure_agent must not audit accepted results again.
            return AgentResult(iterations=2)

    async def conclude(**kwargs):
        events.append(kwargs)
        return judge_case.candidates[1]

    monkeypatch.setattr(debate_ai, "AgentRunner", Runner)
    monkeypatch.setattr(debate_ai, "call_ai_json", conclude)
    result = await run_sdk(monkeypatch, judge_case)
    assert result.model_dump() == judge_case.candidates[1].model_dump()
    assert judge_case.review.await_count == 3  # One funding exception plus exactly two fact reviews.
    assert len(events) == int(fallback)
