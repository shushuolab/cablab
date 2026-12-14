"""Dialogue contracts and AI context propagation, without database fixtures."""

import copy
import json

import pytest
from app.models.question import Question
from app.schemas.question import validate_content
from app.schemas.question_dialogue import QuestionDialogue
from app.services import question_generator
from app.services.grading import grade_by_type
from app.utils.question_content import question_context_text
from pydantic import ValidationError

DIALOGUE = {
    "participants": [{"id": "fold", "name": "小林"}, {"id": "glyph", "name": "小周"}],
    "messages": [
        {"speaker": "fold", "text": "甲事务还没提交，乙事务就读到了它修改的数据。"},
        {"speaker": "glyph", "text": "如果甲事务随后回滚呢？"},
        {"speaker": "fold", "text": "乙事务读到的数据就从未正式生效。"},
    ],
}


@pytest.mark.parametrize("count", [1, 2, 3])
def test_dialogue_supports_one_to_three_distinct_mascots(count):
    ids = ["fold", "glyph", "hollow"][:count]
    dialogue = {
        "participants": [{"id": mid, "name": f"角色{i}"} for i, mid in enumerate(ids)],
        "messages": [{"speaker": ids[i % count], "text": "一条讨论消息。"} for i in range(3)],
    }
    assert QuestionDialogue.model_validate(dialogue).model_dump() == dialogue


@pytest.mark.parametrize("invalid", ["unknown", "duplicate_id", "duplicate_name", "unused", "empty", "long"])
def test_malformed_dialogue_is_rejected(invalid):
    dialogue = copy.deepcopy(DIALOGUE)
    if invalid == "unknown":
        dialogue["messages"][0]["speaker"] = "hollow"
    elif invalid == "duplicate_id":
        dialogue["participants"][1]["id"] = "fold"
    elif invalid == "duplicate_name":
        dialogue["participants"][1]["name"] = "小林"
    elif invalid == "unused":
        dialogue["participants"].append({"id": "hollow", "name": "小许"})
    elif invalid == "empty":
        dialogue["messages"][0]["text"] = "  "
    else:
        dialogue["messages"][0]["text"] = "字" * 141
    with pytest.raises(ValidationError):
        QuestionDialogue.model_validate(dialogue)


@pytest.mark.parametrize("qtype,answer", [("choice_single", "B"), ("true_false", "true")])
def test_dialogue_keeps_grading_and_safe_public_content(qtype, answer):
    content = {"stem": "小林描述的是脏读。", "dialogue": DIALOGUE}
    if qtype == "choice_single":
        content["options"] = [{"label": "A", "text": "幻读"}, {"label": "B", "text": "脏读"}]
    data = question_generator._parse_question_response(
        json.dumps(
            {
                "explanation": "结合题设条件与知识点说明正确解法。",
                "type": qtype,
                "content": content,
                "standard_answer": answer,
            }
        ),
        qtype,
    )
    question = Question(type=qtype, content_json=data.content.model_dump(exclude_none=True), standard_answer=answer)
    safe = question_generator.strip_answer_for_frontend(question)
    assert "correct_answer" not in safe
    assert validate_content(qtype, safe).dialogue.model_dump() == DIALOGUE
    assert grade_by_type(qtype, question.content_json, answer, answer)
    with pytest.raises(ValueError):
        grade_by_type(qtype, question.content_json, "wrong", answer)


@pytest.mark.parametrize("qtype,answer", [("choice_single", "B"), ("true_false", "true")])
def test_bundled_explanation_preserves_conversation_evidence(qtype, answer):
    from app.schemas.question import GeneratedQuestion

    content = {"stem": "小林描述的是脏读。", "dialogue": DIALOGUE}
    if qtype == "choice_single":
        content["options"] = [{"label": "A", "text": "幻读"}, {"label": "B", "text": "脏读"}]
    result = GeneratedQuestion.model_validate(
        {
            "type": qtype,
            "content": content,
            "standard_answer": answer,
            "explanation": "乙事务读到了甲事务尚未提交的修改；甲事务回滚后该值无效，因此属于脏读。",
        }
    )
    assert result.content.dialogue.model_dump() == DIALOGUE
    assert "尚未提交" in result.explanation


def test_plain_question_context_is_unchanged():
    assert question_context_text({"stem": "普通题目"}) == "普通题目"
