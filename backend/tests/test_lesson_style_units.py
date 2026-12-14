"""自动课堂呈现策略不会覆盖显式偏好，也不污染其他功能的偏好。"""

import pytest
from app.services.learning_preferences import _lesson_style_guidance, _render_preference_block


def test_no_preferences_enables_per_lesson_editorial_choice():
    guidance = _lesson_style_guidance(None, [("锁机制", None)])
    assert "THIS lesson" in guidance
    assert "existing output schema" in guidance
    assert "not a saved or inferred user preference" in guidance
    assert _render_preference_block(None, [("锁机制", None)]) == ""


@pytest.mark.parametrize(
    "prefs,notes",
    [
        ({"style_tags": ["案例"]}, []),
        ({"style_note": "简洁"}, []),
        ({"general_notes": ["结合工作"]}, []),
        (None, [("锁", "用银行转账举例")]),
    ],
)
def test_explicit_preferences_suppress_automatic_style(prefs, notes):
    assert _lesson_style_guidance(prefs, notes) == ""


def test_source_constraints_survive_automatic_style():
    prefs = {"ai_notes": ["仅用官方文档"], "file_notes": ["用户上传的材料"]}
    assert "仅用官方文档" in _render_preference_block(prefs, [])
    assert "Honor source constraints" in _lesson_style_guidance(prefs, [])
