"""Public card citations must use frozen, actually cited excerpts."""

from app.api.v1.knowledge_cards import _evidence_sources


def test_card_sources_do_not_expose_uncited_or_replace_historical_text():
    old = {"material_title": "讲义.pdf", "origin": "第 3 页", "text": "旧版规则", "cells": []}
    snapshot = {
        "evidence": {"document:1:block": old, "other:1:block": {"text": "未引用的私有资料"}},
        "references": ["document:1:block", "document:1:block", "missing"],
    }
    sources = _evidence_sources(snapshot)
    assert len(sources) == 1
    assert sources[0]["text"] == "旧版规则"
    assert sources[0]["origin"] == "第 3 页"
    assert sources[0]["material_id"] == "document"
    assert "未引用" not in str(sources)


def test_legacy_card_without_receipts_has_no_fabricated_citations():
    assert _evidence_sources(None) == []
    assert _evidence_sources({"evidence": {"document:1:block": {"text": "已读但未引用"}}}) == []
