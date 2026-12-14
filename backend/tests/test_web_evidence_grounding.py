"""Evidence propagation across real grounding policy, local tools, and cached audits."""

import json
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from app.services import material_grounding as grounding
from app.services.agent_runner import AgentRunner
from app.services.web_evidence import WebEvidenceReader

from tests.test_material_grounding_units import context
from tests.test_web_evidence_units import source

pytestmark = pytest.mark.asyncio


async def test_supplementary_note_allows_read_web_facts_and_audit_cache_tracks_body(monkeypatch):
    evidence = context("topic")
    evidence.blocks["ref1"]["role"] = "reference"
    first, updated = source(), source("Updated actual source")
    calls = []

    async def audit(**kwargs):
        payload = json.loads(kwargs["messages"][1]["content"])
        calls.append(payload)
        return grounding.EvidenceReview(supported=True, references=[payload["evidence"][-1]["reference"]])

    monkeypatch.setattr(grounding, "resolve_and_call_ai_json_schema", audit)
    for web in (first, first, updated):
        assert await grounding.review_output(evidence, "Sourced claim", external_evidence=[web]) == []
    assert len(calls) == 2
    assert calls[0]["effective_policy"]["materials_only"] is False
    assert calls[0]["effective_policy"]["web_sources_allowed"] is True
    assert calls[0]["evidence"][-1]["text"] == first.text
    assert first.reference in calls[0]["allowed_references"]
    assert evidence.last_references == []  # Saved-material block consumers never receive web IDs.


async def test_materials_only_ignores_web_body_and_rejects_web_reference(monkeypatch):
    evidence, web = context(), source()
    audit = AsyncMock(return_value=grounding.EvidenceReview(supported=True, references=[web.reference]))
    monkeypatch.setattr(grounding, "resolve_and_call_ai_json_schema", audit)
    issues = await grounding.review_output(evidence, "Claim", external_evidence=[web])
    payload = json.loads(audit.call_args.kwargs["messages"][1]["content"])
    assert payload["effective_policy"]["web_sources_allowed"] is False
    assert web.text not in json.dumps(payload)
    assert web.reference not in payload["allowed_references"]
    assert any("未实际读取" in issue for issue in issues)


async def test_web_cannot_replace_required_primary_material_for_question(monkeypatch):
    evidence, web = context("topic"), source()
    audit = AsyncMock(return_value=grounding.EvidenceReview(supported=True, references=[web.reference], answer="A"))
    monkeypatch.setattr(grounding, "resolve_and_call_ai_json_schema", audit)
    candidate = {"content": {"options": [{"label": "A", "text": "37天"}]}, "standard_answer": "A"}
    issues = await grounding.review_output(evidence, candidate, question=True, external_evidence=[web])
    assert any("网页不能替代" in issue for issue in issues)


async def test_reader_preloads_two_versions_and_reads_others_without_network():
    sources = [source(f"Body {n}", n) for n in range(3)]
    reader, runner = WebEvidenceReader(sources), MagicMock()
    prompt = reader.prompt()
    assert sources[0].text not in prompt and sources[2].text in prompt
    assert {item.reference for item in reader.observed()} == {item.reference for item in sources[1:]}
    reader.register(runner)
    name, _, params, read = runner.register_tool.call_args.args
    assert name == "read_web_evidence"
    assert json.loads(await read(params(reference=sources[0].reference)))["text"] == sources[0].text
    assert len(reader.observed()) == 3


@pytest.mark.parametrize("restricted", [True, False])
async def test_agent_policy_controls_saved_web_tools_and_audit(monkeypatch, restricted):
    web = source()
    reader = WebEvidenceReader([web])
    runner = AgentRunner(MagicMock(), "test")
    evidence = context() if restricted else None
    monkeypatch.setattr(grounding, "load_context", AsyncMock(return_value=None))
    audit = AsyncMock(return_value=[])
    monkeypatch.setattr(grounding, "review_output", audit)
    result = await grounding.configure_agent(runner, None, uuid4(), [], context=evidence, web_evidence=reader)
    assert result is not None
    if restricted:
        assert not reader.observed()
        assert "read_web_evidence" not in {tool.name for tool in runner._tools}
    else:
        assert reader.observed() == [web]
        assert "read_web_evidence" in {tool.name for tool in runner._tools}
    await runner._evidence_check("Final artifact")
    assert audit.call_args.kwargs["external_evidence"] == ([] if restricted else [web])
