"""Native strict generation contracts, descriptive fields and blind-review boundaries."""

import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest
from app.prompts.question_prompts import (
    CORRECTION_DRAFT_EXAMPLE,
    QUESTION_FORMAT_EXAMPLES,
    QUESTION_FORMAT_INSTRUCTIONS,
)
from app.schemas.correction_generation import CorrectionQualityIssues
from app.schemas.question import REFERENCE_TYPES, QuestionTypePlan
from app.services import material_grounding, question_generator
from app.services.agent_runner import AgentCompletionRejectedError, AgentError, AgentRunner
from app.services.ai_call import AIResponseError
from openai import BadRequestError
from pydantic import ValidationError

from tests.test_material_grounding_units import context
from tests.test_question_interactions import CASES


def wire_question(qtype, content, answer):
    if qtype == "classification":
        answer = [{"item_id": item_id, "category_id": category_id} for item_id, category_id in answer.items()]
    return {
        "type": qtype,
        "content": {**content, "dialogue": None},
        "standard_answer": answer,
        "explanation": "结合题目条件分析各条目的实际关系，得到完整答案。",
    }


def test_native_schema_is_closed_descriptive_and_scoped_to_allowed_types():
    response_format = question_generator._question_response_format(REFERENCE_TYPES)
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["strict"] is True
    schema = response_format["json_schema"]["schema"]
    assert schema["type"] == "object" and "anyOf" not in schema
    assert schema["properties"]["type"]["enum"] == list(REFERENCE_TYPES)
    assert "classification uses an array" in schema["properties"]["standard_answer"]["description"]
    assert "erroneous" in schema["$defs"]["CorrectionAnswer"]["properties"]["segment_id"]["description"]

    def check(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node["properties"])
                assert all(field.get("description") for field in node["properties"].values())
            for value in node.values():
                check(value)
        elif isinstance(node, list):
            for value in node:
                check(value)

    check(schema)
    single = question_generator._question_response_format(("sequence",))
    assert single["json_schema"]["schema"]["properties"]["type"]["enum"] == ["sequence"]
    assert response_format["json_schema"]["schema"]["properties"]["type"]["enum"] == list(REFERENCE_TYPES)
    for invalid in [(), ("unknown",)]:
        with pytest.raises(ValueError):
            question_generator._question_response_format(invalid)


@pytest.mark.parametrize("qtype,content,answer,wrong", CASES)
def test_native_answers_normalize_to_existing_storage_and_grading_contract(qtype, content, answer, wrong):
    raw = wire_question(qtype, content, answer)
    if qtype == "classification":
        raw["standard_answer"].reverse()
    parsed = question_generator._parse_question_response(json.dumps(raw))
    assert parsed.standard_answer == answer
    assert "dialogue" not in parsed.content.model_dump(exclude_none=True)


@pytest.mark.parametrize("segment_index,option_index,reject", [(1, 0, True), (0, 0, False), (1, 1, False)])
def test_only_an_unchanged_correct_repair_blocks_generation(segment_index, option_index, reject):
    qtype, content, answer, _ = CASES[1]
    corrections = [option.copy() for option in content["corrections"]]
    corrections[option_index]["text"] = content["segments"][segment_index]["text"]
    content = {**content, "corrections": corrections}

    raw = json.dumps(wire_question(qtype, content, answer))
    if reject:
        with pytest.raises(ValueError, match="正确修正与要替换的原句完全相同"):
            question_generator._parse_question_response(raw)
    else:
        assert question_generator._parse_question_response(raw).standard_answer == answer
    historical_question = SimpleNamespace(type=qtype, content_json=content)
    assert question_generator.strip_answer_for_frontend(historical_question) == content


def test_assignment_wire_objects_reject_duplicates_and_unrecognized_fields():
    qtype, content, answer, _ = CASES[2]
    raw = wire_question(qtype, content, answer)
    raw["standard_answer"].append(raw["standard_answer"][0])
    with pytest.raises(ValueError, match="exactly once"):
        question_generator._parse_question_response(json.dumps(raw))
    raw = wire_question(qtype, content, answer)
    raw["standard_answer"][0]["explanation"] = "hidden answer"
    with pytest.raises(ValueError):
        question_generator._parse_question_response(json.dumps(raw))


@pytest.mark.parametrize(
    "kind,model",
    [
        ("sequence", "SequenceContent"),
        ("classification", "ClassificationContent"),
        ("true_false", "BaseContent"),
    ],
)
def test_selected_type_constrains_content_and_native_answer_shapes(kind, model):
    schema = question_generator._question_response_format((kind,))["json_schema"]["schema"]
    assert schema["properties"]["content"]["$ref"] == "#/$defs/" + model
    answer = schema["properties"]["standard_answer"]
    if kind in {"classification", "sequence"}:
        assert answer["type"] == "array"
        assert "anyOf" not in answer
    else:
        assert answer["enum"] == ["true", "false"]


def test_selected_correction_requests_a_result_label_and_typed_values():
    fmt = question_generator._question_response_format(("locate_correct",))["json_schema"]
    assert fmt["name"] == "CorrectionGenerationOutput"
    props = fmt["schema"]["properties"]
    assert props["type"]["const"] == "locate_correct"
    assert set(props["content"]["properties"]) == {
        "stem",
        "facts_before",
        "facts_after",
        "result_label",
        "result_type",
        "baseline",
        "unit",
        "scenarios",
    }
    assert set(props) == {"type", "content", "explanation"}


def correction_draft():
    return deepcopy(CORRECTION_DRAFT_EXAMPLE)


@pytest.mark.parametrize("bad_label", ["F—B的音程度数", "f/16的景深", "保留：甲。"])
def test_result_label_cannot_embed_settings_or_a_sentence(bad_label):
    raw = correction_draft()
    raw["content"]["result_label"] = bad_label
    with pytest.raises(ValueError, match="result_label"):
        question_generator._parse_question_response(json.dumps(raw), "locate_correct")


def test_correction_requires_three_distinct_conditions():
    raw = correction_draft()
    scenarios = raw["content"]["scenarios"]
    scenarios[1]["condition"] = scenarios[0]["condition"]
    with pytest.raises(ValueError, match="不同的具体条件"):
        question_generator._parse_question_response(json.dumps(raw), "locate_correct")


@pytest.mark.parametrize("values", [["1", "1.00", "3"], ["1人", "2", "3"], ["甲", "2", "3"]])
def test_quantity_rejects_equal_or_non_numeric_results(values):
    raw = correction_draft()
    for scenario, value in zip(raw["content"]["scenarios"], values, strict=True):
        scenario["outcome"] = value
    with pytest.raises(ValueError, match="数量题"):
        question_generator._parse_question_response(json.dumps(raw), "locate_correct")


@pytest.mark.parametrize("names", [["甲", "乙", "丙"], ["岚柜", "禾柜", "汀柜"]])
def test_object_results_use_exact_objects_introduced_in_shared_facts(names):
    raw = correction_draft()
    for scenario, name in zip(raw["content"]["scenarios"], names, strict=True):
        scenario["outcome"] = name
    raw["content"].update(
        result_type="object",
        result_label="归入对象",
        unit="",
        facts_before=["可选对象：" + "、".join(names) + "。"],
    )
    result = question_generator._parse_question_response(json.dumps(raw), "locate_correct", scenario_indices=(1, 2))
    text = next(o.text for o in result.content.corrections if o.id == result.standard_answer["option_id"])
    assert text == f"归入对象：{names[1]}。"
    raw["content"].update(facts_before=[], facts_after=[])
    with pytest.raises(ValueError, match="共用事实"):
        question_generator._parse_question_response(json.dumps(raw), "locate_correct")


def test_change_results_grade_the_selected_observation_in_any_order_against_a_shared_baseline():
    raw = correction_draft()
    draft = raw["content"]
    draft.update(result_type="change", result_label="景深变化", unit="", baseline="原光圈为 f/4。", facts_after=[])
    expected = [("采用 f/2.8。", "减少"), ("采用 f/4。", "不变"), ("采用 f/11。", "增加")]
    for scenario, (condition, outcome) in zip(draft["scenarios"], expected, strict=True):
        scenario.update(condition=condition, outcome=outcome, reason=None)
    for i, (condition, value) in enumerate(expected):
        result = question_generator._parse_question_response(
            json.dumps(raw), "locate_correct", scenario_indices=(i, (i + 1) % 3)
        )
        segments = [segment.text for segment in result.content.segments]
        assert "比较基准：原光圈为 f/4。" in segments
        assert condition in segments
        repair = next(o.text for o in result.content.corrections if o.id == result.standard_answer["option_id"])
        assert repair == f"景深变化：{value}。"
    draft["scenarios"][2]["outcome"] = "减少"
    with pytest.raises(ValueError, match="分别得出"):
        question_generator._parse_question_response(json.dumps(raw), "locate_correct")
    draft["scenarios"][2]["outcome"] = "增加"
    draft["baseline"] = None
    with pytest.raises(ValueError, match="比较基准"):
        question_generator._parse_question_response(json.dumps(raw), "locate_correct")


@pytest.mark.parametrize("selected,mistake", [(0, 1), (0, 2), (1, 0), (1, 2), (2, 0), (2, 1)])
def test_same_three_options_grade_according_to_selected_observation(selected, mistake):
    raw = correction_draft()
    draft = raw["content"]
    scenarios = draft["scenarios"]
    question = question_generator._parse_question_response(
        json.dumps(raw), "locate_correct", scenario_indices=(selected, mistake)
    )
    lines = [segment.text for segment in question.content.segments]
    assert lines == [
        *draft["facts_before"],
        scenarios[selected]["condition"],
        f"受理人数：{scenarios[mistake]['outcome']}人。",
        *draft["facts_after"],
    ]
    repair = next(c for c in question.content.corrections if c.id == question.standard_answer["option_id"])
    assert repair.text == f"受理人数：{scenarios[selected]['outcome']}人。"
    assert {option.text for option in question.content.corrections} == {
        "受理人数：1人。",
        "受理人数：2人。",
        "受理人数：0人。",
    }
    assert question.explanation == raw["explanation"] + scenarios[selected]["reason"]


@pytest.mark.asyncio
async def test_scoped_correction_expands_outcomes_before_material_review_and_delivery(monkeypatch):
    raw = correction_draft()
    evidence = context()
    monkeypatch.setattr(
        question_generator,
        "resolve_ai_call",
        AsyncMock(return_value=SimpleNamespace(client=MagicMock(), model="test", enable_thinking=False, temperature=0)),
    )
    sample_indices = MagicMock(return_value=[2, 0])
    monkeypatch.setattr(question_generator.random, "sample", sample_indices)
    review = AsyncMock(return_value=[])
    monkeypatch.setattr(material_grounding, "review_output", review)

    async def run(self, **kwargs):
        text = json.dumps(raw, ensure_ascii=False)
        assert kwargs["max_completion_rounds"] == 2
        broken = correction_draft()
        broken["content"]["result_label"] = "没有结果槽。"
        assert await kwargs["completion_check"](json.dumps(broken))
        assert await kwargs["completion_check"](text) is None
        assert await self._evidence_check(text) == []
        return SimpleNamespace(final_text=text)

    monkeypatch.setattr(AgentRunner, "run", run)
    result = await question_generator._run_question_agent(
        None, evidence.user_id, "验证材料", allowed_types=("locate_correct",), kp_id=uuid4(), evidence=evidence
    )
    assert result == review.await_args.args[1]
    public = result.content.model_dump(exclude_none=True)
    assert set(public) == {"segments", "stem", "corrections"}
    assert [s["text"] for s in public["segments"]] == [
        *raw["content"]["facts_before"],
        raw["content"]["scenarios"][2]["condition"],
        "受理人数：2人。",
        *raw["content"]["facts_after"],
    ]
    assert set(result.standard_answer) == {"segment_id", "option_id"}
    repair = next(c for c in public["corrections"] if c["id"] == result.standard_answer["option_id"])
    assert repair["text"] == "受理人数：0人。"
    sample_indices.assert_called_once_with(range(3), 2)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "refs,source_issue,can_switch", [(["ref1"], False, True), ([], False, False), (["ref1"], True, False)]
)
async def test_material_correction_distinguishes_authoring_issues_from_source_problems(
    monkeypatch, refs, source_issue, can_switch
):
    result = material_grounding.EvidenceReview(
        supported=False, source_issue=source_issue, issues=["需要修改纠错项。"], references=refs
    )
    monkeypatch.setattr(material_grounding, "resolve_and_call_ai_json_schema", AsyncMock(return_value=result))
    issue_list = await material_grounding.review_output(
        context(), QUESTION_FORMAT_EXAMPLES["locate_correct"], question=True
    )
    assert issue_list and isinstance(issue_list, CorrectionQualityIssues) == can_switch


@pytest.mark.asyncio
@pytest.mark.parametrize("transport_failure", [False, True])
@pytest.mark.parametrize("duplicate_values", [False, True])
async def test_only_exhausted_content_repairs_allow_a_different_type(monkeypatch, transport_failure, duplicate_values):
    draft = correction_draft()
    if duplicate_values:
        scenarios = draft["content"]["scenarios"]
        scenarios[0]["outcome"] = scenarios[1]["outcome"]
    else:
        draft["content"]["result_label"] = "F—B"
    raw = json.dumps(draft, ensure_ascii=False)
    monkeypatch.setattr(
        question_generator,
        "resolve_ai_call",
        AsyncMock(return_value=SimpleNamespace(client=MagicMock(), model="test", enable_thinking=False, temperature=0)),
    )

    async def run(self, **kwargs):
        issues = await kwargs["completion_check"](raw)
        assert issues
        assert kwargs["max_completion_rounds"] == 0
        if transport_failure:
            raise AgentError("本轮网络失败")
        raise AgentCompletionRejectedError(issues)

    monkeypatch.setattr(AgentRunner, "run", run)
    with pytest.raises(AIResponseError) as caught:
        await question_generator._run_question_agent(None, uuid4(), "测试", allowed_types=("locate_correct",))
    assert isinstance(caught.value, question_generator.CorrectionQualityError) != transport_failure


def test_type_rotation_only_uses_interactions_the_model_found_suitable():
    pick = question_generator._pick_suitable_type
    allowed = REFERENCE_TYPES
    recent = ["choice_single"] * 5
    assert pick(["choice_single", "classification", "locate_correct"], allowed, recent) == "classification"
    assert pick(["choice_single"], allowed, recent) == "choice_single"
    assert pick(["choice_single", "sequence"], allowed, ["sequence", "choice_single"]) == "choice_single"
    assert pick(["true_false", "locate_correct"], allowed, recent) == "locate_correct"
    with pytest.raises(AIResponseError):
        pick(["true_false"], allowed, recent)


@pytest.mark.asyncio
async def test_type_planner_uses_native_schema_before_recent_history_ranking(monkeypatch):
    planner = AsyncMock(return_value=QuestionTypePlan(suitable_types=["choice_single", "classification"]))
    monkeypatch.setattr(question_generator, "resolve_and_call_ai_json_schema", planner)
    result = await question_generator._select_question_type(
        None, uuid4(), {"target": "识别两类业务负载"}, REFERENCE_TYPES, ["choice_single"] * 5
    )
    assert result == "classification"
    request = planner.call_args.kwargs
    assert request["schema"] is QuestionTypePlan
    assert request["function_point"] == "question_generation"
    assert json.loads(request["messages"][1]["content"])["allowed_types"] == list(REFERENCE_TYPES)


def test_review_schema_binds_full_reference_ids_and_excludes_section_numbers():
    reference = "134652cc-d218-437a-9333-9ff6dd5c7488:1:s2"
    schema = material_grounding._review_schema([reference])
    valid = {"supported": True, "issues": [], "references": [reference], "answer": "B"}
    assert schema.model_validate(valid).references == [reference]
    for invalid in ["s2", "4.7", "not-read"]:
        with pytest.raises(ValidationError):
            schema.model_validate(valid | {"references": [invalid]})
    with pytest.raises(ValidationError):
        material_grounding._review_schema([]).model_validate(valid)


@pytest.mark.asyncio
async def test_native_classification_is_normalized_before_blind_and_complete_review(monkeypatch):
    qtype, content, answer, _ = CASES[2]
    evidence = context()
    calls = []

    async def review(**kwargs):
        calls.append(json.loads(kwargs["messages"][1]["content"]))
        independent_answer = (
            [{"item_id": key, "category_id": value} for key, value in answer.items()]
            if calls[-1]["review_mode"] == "blind_question"
            else None
        )
        return kwargs["schema"].model_validate(
            {"supported": True, "issues": [], "references": ["ref1"], "answer": independent_answer}
        )

    monkeypatch.setattr(material_grounding, "resolve_and_call_ai_json_schema", review)
    runner = AgentRunner(MagicMock(), "test")
    await material_grounding.configure_agent(
        runner,
        None,
        evidence.user_id,
        [],
        context=evidence,
        question=True,
        question_parser=question_generator._parse_question_response,
    )
    raw = wire_question(qtype, content, answer)
    raw["explanation"] = "依据资料逐项归类。"
    assert await runner._evidence_check(json.dumps(raw)) == []
    assert "standard_answer" not in calls[0]["candidate"]
    assert "explanation" not in calls[0]["candidate"]
    assert calls[0]["candidate"]["type"] == qtype
    assert calls[1]["candidate"]["standard_answer"] == answer
    assert calls[1]["candidate"]["explanation"] == raw["explanation"]


@pytest.mark.asyncio
async def test_schema_rejection_is_not_downgraded_to_json_object(monkeypatch):
    client = MagicMock()
    request = httpx.Request("POST", "https://schema-test.invalid/completions")
    client.chat.completions.create = AsyncMock(
        side_effect=BadRequestError(
            "json_schema unsupported",
            response=httpx.Response(400, request=request),
            body={"error": "unsupported"},
        )
    )
    monkeypatch.setattr(
        question_generator,
        "resolve_ai_call",
        AsyncMock(
            return_value=SimpleNamespace(
                client=client,
                model="unsupported-test",
                enable_thinking=False,
                temperature=0.5,
                user_profile_block="",
            )
        ),
    )
    with pytest.raises(AIResponseError, match="json_schema unsupported"):
        await question_generator._run_question_agent(
            None, uuid4(), "Return a JSON question.", allowed_types=("sequence",)
        )
    assert client.chat.completions.create.call_count == 1
    sent = client.chat.completions.create.call_args.kwargs
    assert sent["response_format"]["type"] == "json_schema"
    assert sent["response_format"]["json_schema"]["strict"] is True
    assert "response_format" not in sent["extra_body"]


@pytest.mark.asyncio
@pytest.mark.parametrize("qtype", ["classification", "locate_correct"])
async def test_real_sdk_delivers_a_valid_structured_topic_question_in_one_call(monkeypatch, qtype):
    from openai import AsyncOpenAI

    if qtype == "locate_correct":
        wire = correction_draft()
        monkeypatch.setattr(question_generator.random, "sample", lambda population, k: [0, 1])
        answer = {"segment_id": "s2", "option_id": "c3"}
    else:
        _, content, answer, _ = CASES[2]
        wire = wire_question(qtype, content, answer)
    requests = []

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        assert body["response_format"]["type"] == "json_schema"
        assert body["response_format"]["json_schema"]["strict"] is True
        type_field = body["response_format"]["json_schema"]["schema"]["properties"]["type"]
        assert type_field.get("enum", [type_field.get("const")]) == [qtype]
        if qtype == "locate_correct":
            prompt = body["messages"][0]["content"]
            assert '"scenarios": [' in prompt and '"result_type": "quantity"' in prompt
            assert '"standard_answer":' not in prompt
            assert "segment_id" not in prompt and "option_id" not in prompt
            assert "content.segments" not in prompt and "content.corrections" not in prompt
        return httpx.Response(
            200,
            json={
                "id": "schema-output",
                "object": "chat.completion",
                "created": 1,
                "model": "schema-test",
                "choices": [
                    {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps(wire)}}
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
        )

    async with AsyncOpenAI(
        api_key="test",
        base_url="https://schema-test.invalid/v1",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    ) as client:
        monkeypatch.setattr(
            question_generator,
            "resolve_ai_call",
            AsyncMock(
                return_value=SimpleNamespace(
                    client=client,
                    model="schema-test",
                    enable_thinking=False,
                    temperature=0.5,
                    user_profile_block="",
                )
            ),
        )
        result = await question_generator._run_question_agent(
            None, uuid4(), QUESTION_FORMAT_INSTRUCTIONS, allowed_types=(qtype,)
        )
    assert result.standard_answer == answer
    assert len(requests) == 1
