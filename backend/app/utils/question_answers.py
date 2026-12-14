"""Human-readable answers for every teaching and history consumer."""

from app.schemas.question import Answer


def format_answer(question_type: str, content: dict, answer: Answer | None) -> str:
    if answer is None or answer == "":
        return "未作答"
    if question_type == "true_false":
        return "正确" if answer == "true" else "错误"
    if question_type == "choice_single":
        return next(
            (f"{o['label']}. {o['text']}" for o in content.get("options", []) if o["label"] == answer), "未作答"
        )
    texts = {
        item["id"]: item["text"]
        for field in ("items", "segments", "corrections", "categories")
        for item in content.get(field, [])
    }
    if question_type == "sequence" and isinstance(answer, list):
        return " → ".join(texts.get(item, "未知条目") for item in answer)
    if question_type == "locate_correct" and isinstance(answer, dict):
        return (
            f"{texts.get(answer.get('segment_id'), '未选择句子')} → {texts.get(answer.get('option_id'), '未选择修正')}"
        )
    if question_type == "classification" and isinstance(answer, dict):
        return "；".join(
            f"{item['text']}：{texts.get(answer.get(item['id']), '未归类')}" for item in content.get("items", [])
        )
    return "未作答"
