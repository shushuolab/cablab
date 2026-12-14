"""Structural grading, opaque presentation, and human-readable context."""

import copy
import json

import pytest
from app.schemas.question import GeneratedQuestion, normalize_answer
from app.services.grading import grade_by_type
from app.services.question_generator import randomize_interaction
from app.utils.question_answers import format_answer
from pydantic import ValidationError

CASES = [
    (
        "sequence",
        {
            "stem": "请按顺序排列实验。",
            "items": [
                {"id": "a", "text": "随机分组"},
                {"id": "b", "text": "实施教学"},
                {"id": "c", "text": "统一测试"},
            ],
        },
        ["a", "b", "c"],
        ["b", "a", "c"],
    ),
    (
        "locate_correct",
        {
            "stem": "哪一步推断不成立？",
            "segments": [
                {"id": "s1", "text": "调查发现睡眠长的学生成绩更高。"},
                {"id": "s2", "text": "因此增加睡眠一定能提高成绩。"},
            ],
            "corrections": [
                {"id": "a", "text": "相关不能直接证明因果。"},
                {"id": "b", "text": "睡眠是唯一原因。"},
                {"id": "c", "text": "任何调查都毫无价值。"},
            ],
        },
        {"segment_id": "s2", "option_id": "a"},
        {"segment_id": "s1", "option_id": "a"},
    ),
    (
        "classification",
        {
            "stem": "将实验要素归类。",
            "items": [
                {"id": "a", "text": "光照时长"},
                {"id": "b", "text": "植株高度"},
                {"id": "c", "text": "浇水量"},
                {"id": "d", "text": "土壤类型"},
            ],
            "categories": [
                {"id": "x", "text": "自变量"},
                {"id": "y", "text": "因变量"},
                {"id": "z", "text": "控制变量"},
            ],
        },
        {"a": "x", "b": "y", "c": "z", "d": "z"},
        {"a": "y", "b": "x", "c": "z", "d": "z"},
    ),
]


@pytest.mark.parametrize("qtype,content,answer,wrong", CASES)
def test_structured_answer_roundtrip_and_whole_question_grading(qtype, content, answer, wrong):
    question = GeneratedQuestion.model_validate(
        {
            "explanation": "结合题设条件与知识点说明正确解法。",
            "type": qtype,
            "content": content,
            "standard_answer": answer,
        }
    )
    assert question.standard_answer == answer
    assert grade_by_type(qtype, content, answer, answer)
    assert not grade_by_type(qtype, content, wrong, answer)
    assert "未作答" not in format_answer(qtype, content, answer)
    if isinstance(answer, dict):
        assert normalize_answer(qtype, content, dict(reversed(list(answer.items())))) == answer


@pytest.mark.parametrize("qtype,content,answer,wrong", CASES)
def test_incomplete_unknown_and_encoded_answers_are_rejected(qtype, content, answer, wrong):
    incomplete = answer[:-1] if isinstance(answer, list) else dict(list(answer.items())[:-1])
    for invalid in [None, "", json.dumps(answer), incomplete, ["unknown"], {"unknown": "unknown"}]:
        with pytest.raises(ValueError):
            normalize_answer(qtype, content, invalid)


@pytest.mark.parametrize("qtype,content,answer,wrong", CASES)
def test_opaque_randomization_preserves_the_actual_solution(qtype, content, answer, wrong):
    before = copy.deepcopy(content)
    public, correct = randomize_interaction(qtype, content, answer)
    assert content == before
    assert normalize_answer(qtype, public, correct) == correct
    assert set(format_answer(qtype, public, correct).split("；")) == set(
        format_answer(qtype, content, answer).split("；")
    )
    assert all(
        len(item["id"]) == 12
        for field in ["items", "segments", "corrections", "categories"]
        for item in public.get(field, [])
    )
    if qtype == "sequence":
        assert [item["id"] for item in public["items"]] != correct


def test_duplicate_items_and_secret_fields_are_rejected():
    qtype, content, answer, _ = CASES[0]
    for mutated in [{**content, "correct_answer": answer}, {**content, "items": [content["items"][0]] * 3}]:
        with pytest.raises(ValidationError):
            GeneratedQuestion.model_validate(
                {
                    "explanation": "结合题设条件与知识点说明正确解法。",
                    "type": qtype,
                    "content": mutated,
                    "standard_answer": answer,
                }
            )


def test_explanations_resolve_reassigned_ids_to_actual_content():
    qtype, content, answer, _ = CASES[0]
    question = GeneratedQuestion.model_validate(
        {"type": qtype, "content": content, "standard_answer": answer, "explanation": "顺序为a、b、c。"}
    )
    assert question.explanation == "顺序为「随机分组」、「实施教学」、「统一测试」。"


def test_interaction_stem_cannot_repeat_the_reading_material():
    qtype, content, answer, _ = CASES[0]
    with pytest.raises(ValidationError, match="120"):
        GeneratedQuestion.model_validate(
            {
                "explanation": "结合题设条件与知识点说明正确解法。",
                "type": qtype,
                "content": {**content, "stem": "过长的题干" * 40},
                "standard_answer": answer,
            }
        )
