"""Immutable source provenance, constrained authoring, and private/public boundaries."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from app.schemas.debate import DebateTopic
from app.schemas.web_evidence import WebEvidence
from app.services.debate_preparation import topic_schema
from app.services.web_evidence import (
    model_context,
    observed_web_source,
    public_topic,
    saved_web_sources,
    with_web_sources,
)
from pydantic import ValidationError


def source(text="Actual source body", offset=0):
    return WebEvidence(
        url="https://example.com/read",
        text=text,
        fetched_at=datetime(2026, 11, 25, tzinfo=UTC) + timedelta(seconds=offset),
    )


@pytest.mark.parametrize("text", ["", "网页抓取失败: timeout", "联网工具未配置", "抓取成功, 但没有正文"])
def test_failed_reader_results_never_become_sources(text):
    assert observed_web_source("https://example.com/read", text) is None


def test_receipts_are_frozen_stable_and_preserve_multiple_versions_of_same_url():
    first, changed, reread = source(), source("Corrected body"), source(offset=1)
    assert len({item.reference for item in (first, changed, reread)}) == 3
    assert WebEvidence.model_validate_json(first.model_dump_json()).reference == first.reference
    with pytest.raises(ValidationError):
        first.text = "Changed after review"
    topic = with_web_sources(with_web_sources({"title": "Topic"}, [first]), [first, changed, reread])
    assert saved_web_sources(topic) == [first, changed, reread]
    assert with_web_sources({"title": "Topic"}, []) == {"title": "Topic"}


@pytest.mark.parametrize("override", [{"url": "file:///etc/passwd"}, {"text": "x" * 10001}, {"text": ""}])
def test_invalid_or_unbounded_receipts_are_rejected(override):
    with pytest.raises(ValidationError):
        WebEvidence.model_validate({**source().model_dump(), **override})


def test_server_archive_hidden_from_api_and_not_duplicated_in_model_context():
    topic = with_web_sources({"title": "Topic", "material_evidence": {"snapshot": True}}, [source()])
    assert "web_evidence" not in public_topic(topic)
    assert model_context({"topic": topic, "turn": 3}) == {"topic": {"title": "Topic"}, "turn": 3}
    assert "web_evidence" in topic  # Neither helper mutates the persisted archive.
    with pytest.raises(ValidationError):
        DebateTopic.model_validate({"suitable": False, "reason": "测试", "web_evidence": [source().model_dump()]})
    assert "web_evidence" not in str(DebateTopic.model_json_schema())


def test_author_schema_allows_only_observed_sources_and_goal_points():
    kid = str(uuid4())
    schema = topic_schema({kid}, {source().url}, {"real-ref"})
    proof = {"url": source().url, "material_reference": "real-ref", "title": "来源", "fact": "事实"}
    candidate = {"suitable": False, "reason": "测试边界", "kp_ids": [kid], "sources": [proof]}
    schema.model_validate(candidate)
    for invalid in (
        {**candidate, "kp_ids": [str(uuid4())]},
        {**candidate, "sources": [{**proof, "url": "https://example.com/not-read"}]},
        {**candidate, "sources": [{**proof, "material_reference": "invented"}]},
    ):
        with pytest.raises(ValidationError):
            schema.model_validate(invalid)
    no_material = topic_schema({kid}, {source().url}, set())
    with pytest.raises(ValidationError):
        no_material.model_validate(candidate)
    proof["material_reference"] = None
    assert (
        no_material.model_validate({"suitable": False, "reason": "测试边界", "sources": [proof]})
        .sources[0]
        .material_reference
        is None
    )
