"""课程答疑纯函数边界，不使用数据库 fixture。"""

from types import SimpleNamespace

import pytest
from app.schemas.lesson_chat import LessonChatRequest
from app.services.lesson_chat import playback_context, playback_quote
from app.services.lesson_chat_summary import admit_turns
from pydantic import ValidationError


def test_quote_fallbacks_for_old_course_gaps_and_first_sentence():
    lesson = SimpleNamespace(timeline_json=None)
    assert playback_quote(lesson, 12) == ""
    lesson.timeline_json = {
        "beats": [{"text": "段落", "start": 10, "end": 20, "sentences": [{"text": "当前句", "start": 12, "end": 18}]}]
    }
    assert playback_quote(lesson, 0) == ""
    assert playback_quote(lesson, 14) == "当前句"
    assert playback_quote(lesson, 22) == "当前句"


def test_digest_budget_keeps_whole_turns_and_leaves_remainder():
    rows = [SimpleNamespace(content="12345", quote=None) for _ in range(6)]
    kept, truncated = admit_turns(rows, budget=21)
    assert kept == rows[:4] and truncated
    kept, truncated = admit_turns(rows, budget=100)
    assert kept == rows and not truncated


def test_playback_context_keeps_quote_and_surrounding_passage_from_same_beat():
    lesson = SimpleNamespace(
        timeline_json={
            "beats": [
                {"text": "旧段落", "start": 0, "end": 4},
                {
                    "start": 10,
                    "end": 20,
                    "sentences": [
                        {"text": "开启日志，", "start": 10, "end": 12},
                        {"text": "保存每次死锁。", "start": 13, "end": 18},
                    ],
                },
            ]
        }
    )
    assert playback_context(lesson, 11) == ("开启日志，", "开启日志，保存每次死锁。")
    assert playback_context(lesson, 14) == ("保存每次死锁。", "开启日志，保存每次死锁。")
    assert playback_context(lesson, 8) == ("旧段落", "旧段落")
    assert playback_context(lesson, 0) == ("旧段落", "旧段落")
    assert playback_context(SimpleNamespace(timeline_json=None), 14) == ("", "")


@pytest.mark.parametrize("position", [float("nan"), float("inf"), -1, 86401])
def test_position_rejects_invalid_numbers(position):
    from uuid import uuid4

    with pytest.raises(ValidationError):
        LessonChatRequest(message="提问", position_seconds=position, request_id=uuid4())
