"""Lossless question text for explanations, follow-ups and semantic deduplication."""


def question_context_text(content: dict) -> str:
    dialogue = content.get("dialogue")
    stem = content.get("stem") or ""
    parts = [stem]
    for field in ("items", "segments", "corrections", "categories"):
        if content.get(field):
            parts.append(
                {"items": "条目", "segments": "原文", "corrections": "修正方式", "categories": "类别"}[field]
                + ":\n"
                + "\n".join(item["text"] for item in content[field])
            )
    stem = "\n\n".join(parts)
    if not dialogue:
        return stem
    names = {p["id"]: p["name"] for p in dialogue["participants"]}
    messages = "\n".join(f"{names[m['speaker']]}: {m['text']}" for m in dialogue["messages"])
    return f"{messages}\n\n{stem}"
