"""轻松一课术语朗读和字幕映射；不访问数据库或网络。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from app.utils.tts_text import TtsText


@pytest.mark.parametrize(
    "original,spoken",
    [
        ("查询 data_lock_waits 和 performance_schema。", "查询 data lock waits 和 performance schema。"),
        ("`LOCK_DATA`、col_1、utf8mb4_0900_ai_ci、foo__bar", "`LOCK DATA`、col 1、utf8mb4 0900 ai ci、foo  bar"),
        (
            "**加粗**、_斜体_、___、_private、1_000、x_{i}、普通文本",
            "**加粗**、_斜体_、___、_private、1_000、x_{i}、普通文本",
        ),
        ("", ""),
    ],
)
def test_only_identifier_underscores_are_replaced(original, spoken):
    text = TtsText(original)
    assert text.original == original
    assert text.spoken == spoken


def test_subtitles_restore_identifiers_by_position_without_changing_timestamps():
    text = TtsText("data lock waits。data_lock_waits。data lock waits。data_lock_waits。")
    subtitles = [{"text": "data lock waits。", "start": i, "end": i + 0.5} for i in range(4)]
    restored = text.restore_subtitles(subtitles)
    assert [sentence["text"] for sentence in restored] == [
        "data lock waits。",
        "data_lock_waits。",
        "data lock waits。",
        "data_lock_waits。",
    ]
    assert [(s["start"], s["end"]) for s in restored] == [(i, i + 0.5) for i in range(4)]
    assert all(sentence["text"] == "data lock waits。" for sentence in subtitles)


def test_real_provider_markdown_filter_spacing_and_multiple_terms():
    text = TtsText("先查询 `data_lock_waits`。然后比较 data lock waits 和 data_lock_waits。")
    subtitles = [
        {"text": "先查询  data lock waits 。", "start": 0.1, "end": 2.0},
        {"text": "然后比较 data lock waits 和 data lock waits。", "start": 2.2, "end": 5.0},
    ]
    assert [s["text"] for s in text.restore_subtitles(subtitles)] == [
        "先查询  data_lock_waits 。",
        "然后比较 data lock waits 和 data_lock_waits。",
    ]


def test_subtitle_split_within_identifier_and_collapsed_spaces():
    text = TtsText("查询 foo__bar_baz。")
    subtitles = [{"text": "查询 foo bar", "start": 0, "end": 1}, {"text": " baz。", "start": 1, "end": 2}]
    # 跨句边界处的下划线也必须保留，不能丢失标识符结构。
    assert "".join(s["text"] for s in text.restore_subtitles(subtitles)) == "查询 foo__bar_baz。"


def test_unmatched_subtitles_fall_back_to_original_paragraph():
    assert TtsText("data_lock_waits。").restore_subtitles([{"text": "不匹配", "start": 0, "end": 1}]) == []
    subtitles = [{"text": "普通字幕", "start": 0, "end": 1}]
    assert TtsText("普通文本").restore_subtitles(subtitles) is subtitles


@pytest.mark.asyncio
@pytest.mark.parametrize("use_beats", [False, True])
@pytest.mark.parametrize("with_timeline", [False, True])
async def test_lesson_synthesis_preserves_manuscript_and_timeline(monkeypatch, use_beats, with_timeline):
    from app.services import easy_lesson_service as service
    from app.services.jingles import get_jingles
    from app.services.lesson_timeline import LessonTimelineBuilder
    from app.services.script_generator import ScriptBeat

    original = "查询 `data_lock_waits`。"
    lesson = SimpleNamespace(script_text=None, timeline_json=None)
    db = SimpleNamespace(get=AsyncMock(return_value=lesson), commit=AsyncMock())
    storage = SimpleNamespace(append=AsyncMock())
    timeline = LessonTimelineBuilder(sample_rate=48000) if with_timeline else None
    audio = get_jingles()[0].data
    calls = []

    async def fake_tts(text, voice, **kwargs):
        calls.append((text, voice))
        if kwargs["subtitles_out"] is not None:
            kwargs["subtitles_out"].append({"text": "查询  data lock waits 。", "start": 0.1, "end": 1.0})
        yield audio

    monkeypatch.setattr(service, "_update_progress", AsyncMock())
    monkeypatch.setattr(service, "stream_speech", fake_tts)
    size, _ = await service._tts_one_section(
        db,
        uuid4(),
        "test.mp3",
        storage,
        0,
        1,
        original,
        50,
        beats=[ScriptBeat(text=original)] if use_beats else None,
        timeline=timeline,
    )

    assert calls == [("查询 `data lock waits`。", service.speech_voice())]
    assert size == len(audio)
    storage.append.assert_awaited_once_with("test.mp3", audio, 0)
    assert lesson.script_text == original
    if with_timeline:
        beat = lesson.timeline_json["beats"][0]
        assert beat["text"] == original
        assert beat["sentences"] == [{"text": "查询  data_lock_waits 。", "start": 0.1, "end": 1.0}]
    else:
        assert lesson.timeline_json is None
