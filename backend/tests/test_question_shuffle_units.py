"""Option randomization preserves grading and explanation semantics."""

from itertools import permutations

import pytest
from app.services import question_generator
from app.services.ai_call import AIResponseError
from app.services.grading import grade_by_type


@pytest.mark.asyncio
@pytest.mark.parametrize("order", list(permutations(range(4))))
async def test_shuffled_answers_grade_and_explain_the_same_option(monkeypatch, order):
    def shuffle(options):
        options[:] = [options[i] for i in order]

    monkeypatch.setattr(question_generator.random, "shuffle", shuffle)
    texts = ["干扰项一", "正确内容", "干扰项二", "干扰项三"]
    content = {
        "stem": "请选择正确内容。",
        "options": [{"label": label, "text": text} for label, text in zip("ABCD", texts, strict=True)],
    }
    answer = question_generator._shuffle_choice_options(content, "B")
    assert [o["label"] for o in content["options"]] == list("ABCD")
    assert [o["text"] for o in content["options"]] == [texts[i] for i in order]
    assert answer == "ABCD"[order.index(1)]
    for option in content["options"]:
        assert grade_by_type("choice_single", content, option["label"], answer) == (option["text"] == "正确内容")

    # 同一次生成的解析引用选项正文，打乱展示顺序后仍然指向正确概念。
    explanation = "正确内容满足题设；干扰项一不满足条件。"
    from app.schemas.question import GeneratedQuestion

    result = GeneratedQuestion.model_validate(
        {
            "type": "choice_single",
            "content": content,
            "standard_answer": answer,
            "explanation": explanation,
        }
    )
    assert result.explanation == explanation
    assert result.content.options[order.index(1)].text == "正确内容"


@pytest.mark.parametrize("labels,answer", [("AABC", "B"), ("ABCD", "E")])
def test_shuffle_rejects_ambiguous_answers(labels, answer):
    content = {"options": [{"label": label, "text": label} for label in labels]}
    with pytest.raises(AIResponseError):
        question_generator._shuffle_choice_options(content, answer)
