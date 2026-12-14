"""受控卡片协议、草稿替换、字数预算和 API 兼容。"""

import json
from unittest.mock import MagicMock

import pytest
from app.schemas.ai_response import KnowledgeCardAIResponse
from app.schemas.card_diagram import CardOverviewParams, ComparisonParams, StepsParams
from app.schemas.knowledge_card import CardContentResponse
from app.services.card_chat import render_card_content
from app.services.card_diagram_tools import CardDraft
from app.services.knowledge_card import normalize_card
from pydantic import ValidationError


def steps(**over):
    data = {
        "title": "倾听的步骤",
        "steps": [
            {"label": "先听", "summary": "先听完", "detail": "不急于打断"},
            {"label": "确认", "summary": "复述重点", "detail": "你担心的是时间不够，对吗？"},
        ],
    }
    data.update(over)
    return data


def handlers(draft):
    runner = MagicMock()
    draft.register(runner)
    return {call.args[0]: call.args[3] for call in runner.register_tool.call_args_list}


@pytest.mark.asyncio
async def test_draft_roundtrip_and_chat_see_hidden_content():
    draft = CardDraft()
    tools = handlers(draft)
    await tools["set_card_overview"](CardOverviewParams(one_liner="先理解，再回应。", key_reminder="理解不等于赞同。"))
    await tools["add_steps"](StepsParams(**steps()))
    data = normalize_card(KnowledgeCardAIResponse.model_validate(draft.build()))
    payload = CardContentResponse(**data).model_dump()
    assert payload["version"] == 2
    assert payload["diagram"]["steps"][1]["detail"] == "你担心的是时间不够，对吗？"
    assert "你担心的是时间不够" in render_card_content(payload, MagicMock())
    assert payload["sections"] == []


@pytest.mark.asyncio
async def test_diagram_replaces_and_overview_keeps_it():
    draft = CardDraft()
    tools = handlers(draft)
    await tools["add_steps"](StepsParams(**steps()))
    await tools["add_comparison"](
        ComparisonParams(
            title="借入与借出",
            dimensions=["方向", "表达"],
            objects=[
                {"label": label, "values": [{"summary": "方向"}, {"summary": "表达"}]} for label in ["借入", "借出"]
            ],
        )
    )
    await tools["set_card_overview"](CardOverviewParams(one_liner="区分借入与借出"))
    assert draft.build()["diagram"]["kind"] == "comparison"


def test_rejects_coordinates_blank_and_misaligned_values():
    with pytest.raises(ValidationError):
        StepsParams(**steps(x=120))
    bad = steps()
    bad["steps"][0]["label"] = "  "
    with pytest.raises(ValidationError):
        StepsParams(**bad)
    with pytest.raises(ValidationError, match="数量和顺序"):
        ComparisonParams(
            title="比较",
            dimensions=["一", "二"],
            objects=[
                {"label": "甲", "values": [{"summary": "值"}] * 3},
                {"label": "乙", "values": [{"summary": "值"}] * 2},
            ],
        )


def test_completion_and_length_budget():
    draft = CardDraft()
    with pytest.raises(ValueError, match="set_card_overview"):
        draft.build()
    draft.overview = CardOverviewParams(one_liner="只有结论")
    with pytest.raises(ValueError, match="不能只有"):
        draft.build()
    draft.overview = CardOverviewParams(one_liner="结论", explanation="讲清楚就够了")
    assert draft.build()["diagram"] is None
    from app.schemas.card_diagram import StepsDiagram

    draft.diagram = StepsDiagram(title="步骤", steps=[{"label": "标题" * 12, "summary": "文" * 60}] * 6)
    with pytest.raises(ValueError, match="420"):
        draft.build()


def test_legacy_api_keeps_all_sections():
    data = {
        "version": 1,
        "one_liner": "旧卡",
        "key_terms": [],
        "sections": [
            {"heading": "一", "body_markdown": "原文"},
            {"heading": "二", "body_markdown": "原文"},
            {"heading": "三", "body_markdown": "原文"},
        ],
    }
    assert normalize_card(KnowledgeCardAIResponse(**data)) == data
    assert CardContentResponse(**data).diagram is None
    assert "原文" in json.dumps(data, ensure_ascii=False)


def test_tools_expose_no_asset_parameters():
    draft = CardDraft()
    runner = MagicMock()
    draft.register(runner)
    assert set(handlers(draft)) == {"set_card_overview", "add_steps", "add_groups", "add_comparison"}
    for call in runner.register_tool.call_args_list:
        assert "icon_id" not in json.dumps(call.args[2].model_json_schema())
    raw = steps()
    raw["steps"][0]["icon_id"] = "listen"
    with pytest.raises(ValidationError):
        StepsParams(**raw)


def test_legacy_icons_are_ignored_without_mutating_saved_content():
    diagram = {"kind": "steps", **steps()}
    diagram["steps"][0]["icon_id"] = "listen"
    data = {"version": 2, "one_liner": "先理解再回应", "diagram": diagram, "sections": []}
    response = CardContentResponse(**data).model_dump()
    normalized = normalize_card(KnowledgeCardAIResponse(**data))
    assert "icon_id" not in json.dumps(response)
    assert "icon_id" not in json.dumps(normalized)
    assert "icon_id" not in render_card_content(data, MagicMock())
    assert diagram["steps"][0]["icon_id"] == "listen"
    assert response["diagram"]["steps"][1]["detail"] == diagram["steps"][1]["detail"]
