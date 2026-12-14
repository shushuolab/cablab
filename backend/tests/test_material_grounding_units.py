"""Independent answer checks, source-only tool boundaries and deterministic table math."""

import json
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from app.services import material_grounding as grounding
from app.services.agent_runner import AgentError, AgentRunner
from app.services.material_retrieval import MaterialCalculation, calculate
from app.services.web_tools import register_web_tools


def context(mode="materials"):
    kid = str(uuid4())
    block = {
        "reference": "ref1",
        "title": "凭证规则",
        "text": "青色凭证有效期为37天，延期凭证为53天。",
        "material_title": "私有规则",
        "origin": "第1页",
        "kind": "text",
        "cells": [],
        "kp_ids": [kid],
        "target_names": ["有效期"],
        "role": "primary",
        "status": "ready",
    }
    result = grounding.MaterialContext(uuid4(), {kid: mode}, {"ref1": block}, [{"material_id": "m1", "revision": 1}])
    result.prompt()
    return result


@pytest.mark.asyncio
async def test_blind_answer_does_not_see_proposed_answer_or_explanation(monkeypatch):
    evidence = context()
    calls = []

    async def review(**kwargs):
        calls.append(json.loads(kwargs["messages"][1]["content"]))
        return grounding.EvidenceReview(supported=True, references=["ref1"], answer="B")

    monkeypatch.setattr(grounding, "resolve_and_call_ai_json_schema", review)
    candidate = {
        "content": {
            "stem": "青色凭证多久有效？",
            "options": [{"label": "A", "text": "53天"}, {"label": "B", "text": "37天"}],
            "correct_answer": "B",
        },
        "standard_answer": "B",
        "explanation": "B正确，青色凭证是37天。",
    }
    assert await grounding.review_output(evidence, candidate, question=True) == []
    assert "standard_answer" not in calls[0]["candidate"]
    assert "correct_answer" not in calls[0]["candidate"]["content"]
    assert "explanation" not in calls[0]["candidate"]
    assert calls[1]["candidate"]["explanation"] == candidate["explanation"]
    assert candidate["standard_answer"] == "B"
    assert await grounding.review_output(evidence, candidate, question=True) == []
    assert len(calls) == 2  # Exact candidate/context reused, no duplicate paid check.


@pytest.mark.asyncio
async def test_fabricated_or_missing_references_cannot_pass(monkeypatch):
    evidence = context()
    monkeypatch.setattr(
        grounding,
        "resolve_and_call_ai_json_schema",
        AsyncMock(return_value=grounding.EvidenceReview(supported=True, references=["not-read"])),
    )
    issues = await grounding.review_output(evidence, "无依据事实")
    assert any("未实际读取" in issue for issue in issues)
    evidence.review_cache.clear()
    monkeypatch.setattr(
        grounding,
        "resolve_and_call_ai_json_schema",
        AsyncMock(return_value=grounding.EvidenceReview(supported=True, references=[])),
    )
    assert await grounding.review_output(evidence, "无依据事实")


@pytest.mark.asyncio
async def test_strict_loop_rejects_unverified_output_and_disables_all_web(monkeypatch):
    evidence = context()
    client = MagicMock()
    response = MagicMock()
    response.choices[0].message.tool_calls = None
    response.choices[0].message.content = "凭证有效期999天"
    response.usage.total_tokens = 1
    client.chat.completions.create = AsyncMock(return_value=response)
    runner = AgentRunner(client, "test", enable_search=True)
    register_web_tools(runner, include_search=True)
    await grounding.configure_agent(runner, None, evidence.user_id, [], context=evidence)
    monkeypatch.setattr(
        grounding,
        "resolve_and_call_ai_json_schema",
        AsyncMock(
            return_value=grounding.EvidenceReview(supported=False, references=["ref1"], issues=["把37天写成999天"])
        ),
    )
    assert "不能联网" in await runner._execute_tool("web_fetch", '{"url":"https://example.com"}')
    # The direct denied-tool probe marks a pending tool error; reset for the completion check.
    runner._pending_tool_errors.clear()
    with pytest.raises(AgentError):
        await runner.run(messages=[{"role": "user", "content": "解释规则"}], max_iterations=1, max_completion_rounds=0)
    request = client.chat.completions.create.call_args.kwargs
    assert request["extra_body"]["enable_search"] is False
    names = {tool["function"]["name"] for tool in request["tools"]}
    assert "web_fetch" not in names and "web_search" not in names
    assert {"read_learning_evidence", "search_learning_evidence"} <= names
    assert "calculate_learning_table" not in names


def test_table_calculation_uses_exact_saved_cells_and_rejects_units():
    evidence = context()
    evidence.blocks["ref1"].update(kind="table", cells=[["名称", "数值"], ["甲", "0.1"], ["乙", "0.2"]])
    result = json.loads(
        calculate(evidence, MaterialCalculation(reference="ref1", cells=[(2, 2), (3, 2)], operation="sum"))
    )
    assert result["result"] == "0.3"
    evidence.blocks["ref1"]["cells"][1][1] = "10%"
    with pytest.raises(ValueError, match="单位"):
        calculate(evidence, MaterialCalculation(reference="ref1", cells=[(2, 2)], operation="average"))


def test_choice_answer_fields_are_validated_before_delivery():
    from app.services.question_generator import _parse_question_response

    raw = {
        "explanation": "结合题设条件与知识点说明正确解法。",
        "type": "choice_single",
        "content": {"stem": "青色凭证？", "options": [{"label": "A", "text": "37天"}, {"label": "B", "text": "53天"}]},
        "standard_answer": "A",
    }
    assert _parse_question_response(json.dumps(raw)).standard_answer == "A"
    raw["standard_answer"] = "C"
    with pytest.raises(ValueError):
        _parse_question_response(json.dumps(raw))
    raw["standard_answer"] = "A"
    raw["content"]["correct_answer"] = "A"
    with pytest.raises(ValueError):
        _parse_question_response(json.dumps(raw))


@pytest.mark.asyncio
async def test_topic_mode_can_use_common_knowledge_without_optional_reference(monkeypatch):
    evidence = context("topic")
    evidence.blocks["ref1"]["role"] = "reference"
    monkeypatch.setattr(
        grounding,
        "resolve_and_call_ai_json_schema",
        AsyncMock(
            return_value=grounding.EvidenceReview(supported=True, requires_evidence=False, references=[], answer="A")
        ),
    )
    question = {
        "explanation": "结合题设条件与知识点说明正确解法。",
        "type": "choice_single",
        "content": {"stem": "常见知识", "options": [{"label": "A", "text": "正确"}, {"label": "B", "text": "错误"}]},
        "standard_answer": "A",
    }
    assert await grounding.review_output(evidence, question, question=True) == []


@pytest.mark.asyncio
async def test_table_tool_is_offered_only_when_a_ready_table_exists():
    evidence = context()
    evidence.blocks["ref1"].update(kind="table", cells=[["期限", "天数"], ["青色", "37"]])
    runner = AgentRunner(MagicMock(), "test")
    await grounding.configure_agent(runner, None, evidence.user_id, [], context=evidence)
    assert "calculate_learning_table" in {tool["function"]["name"] for tool in runner._build_tool_definitions()}
