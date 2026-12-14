"""Judgment normalization, the unified schema and contextual explanations."""

import pytest
from app.schemas.question import GeneratedQuestion
from app.services.grading import grade_by_type
from app.utils.true_false import display_true_false_answer, normalize_true_false_answer
from pydantic import ValidationError


@pytest.mark.parametrize("raw", ["true", "TRUE", "t", "yes", "正确", "对"])
def test_normalize_true(raw):
    assert normalize_true_false_answer(raw) == "true"


@pytest.mark.parametrize("raw", ["false", "FALSE", "f", "no", "错误", "错"])
def test_normalize_false(raw):
    assert normalize_true_false_answer(raw) == "false"


@pytest.mark.parametrize("raw", [None, "", "B", "maybe", "1"])
def test_invalid_normalization(raw):
    assert normalize_true_false_answer(raw) is None


def test_judgment_grading_and_schema():
    content = {"stem": "光速不变。"}
    assert grade_by_type("true_false", content, "TRUE", "true")
    assert not grade_by_type("true_false", content, "false", "true")
    question = GeneratedQuestion.model_validate(
        {
            "explanation": "结合题设条件与知识点说明正确解法。",
            "type": "true_false",
            "content": content,
            "standard_answer": "true",
        }
    )
    assert question.standard_answer == "true"
    for invalid in ["maybe", [], {"id": "true"}]:
        with pytest.raises(ValidationError):
            GeneratedQuestion.model_validate(
                {
                    "explanation": "结合题设条件与知识点说明正确解法。",
                    "type": "true_false",
                    "content": content,
                    "standard_answer": invalid,
                }
            )
    assert display_true_false_answer("true") == "正确"
    assert display_true_false_answer("false") == "错误"


@pytest.mark.parametrize("explanation", [None, "", "   "])
def test_question_cannot_deliver_without_explanation(explanation):
    with pytest.raises(ValidationError):
        GeneratedQuestion.model_validate(
            {
                "type": "true_false",
                "content": {"stem": "测试判断。"},
                "standard_answer": "false",
                "explanation": explanation,
            }
        )
