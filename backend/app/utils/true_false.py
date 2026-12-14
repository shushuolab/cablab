"""True/false question (判断题) answer helpers.

Canonical storage form is the lowercase English string "true" / "false".
Chinese display mapping happens only at two boundaries: before injecting
into AI prompts (backend) and before rendering to the user (frontend).
"""

TRUE_FALSE_TYPE = "true_false"

_TRUE_SPELLINGS = {"true", "t", "yes", "y", "正确", "对"}
_FALSE_SPELLINGS = {"false", "f", "no", "n", "错误", "错"}


def normalize_true_false_answer(value: str | None) -> str | None:
    """Normalize a free-form true/false answer to "true" / "false".

    Accepts common English/Chinese spellings (case-insensitive, stripped).
    Returns None when the value cannot be recognized.
    """
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    if text in _TRUE_SPELLINGS:
        return "true"
    if text in _FALSE_SPELLINGS:
        return "false"
    return None


def display_true_false_answer(value: str | None) -> str:
    """Map a true/false answer to its Chinese display form ("正确"/"错误").

    Unrecognized values (e.g. choice labels like "B") pass through unchanged.
    """
    normalized = normalize_true_false_answer(value)
    if normalized == "true":
        return "正确"
    if normalized == "false":
        return "错误"
    return "" if value is None else str(value)
