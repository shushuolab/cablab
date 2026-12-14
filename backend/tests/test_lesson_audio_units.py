"""轻松一课音频质量升级的纯函数单元测试 (无 fixture, 不触库不发网络)。

覆盖:
  - tts_client.build_tts_payload: 百炼流式 MP3、码率单位换算、演绎指令与 SSML
  - tts_client.normalize_subtitle_sentence: 字幕事件归一化
  - script_generator.normalize_section_params: content / beats 双形态归一化
  - easy_lesson_service._paragraph_beats: 无 beats 时的段落级拆分兜底
  - utils.mp3_frames: MP3 帧扫描 (采样级精确时长)
  - services.lesson_timeline: 时间轴构建器 (全局偏移/排序/序列化)
"""

import pytest
from app.services.easy_lesson_service import _paragraph_beats
from app.services.jingles import get_jingles
from app.services.lesson_timeline import TIMELINE_VERSION, LessonTimelineBuilder
from app.services.script_generator import (
    LessonSection,
    ScriptBeat,
    SectionBeatsParams,
    SectionContentParams,
    normalize_section_params,
)
from app.services.tts_client import MAX_CONTEXT_TEXT_CHARS, build_tts_payload, normalize_subtitle_sentence
from app.utils.mp3_frames import scan_mp3


class TestBuildTtsPayload:
    def test_defaults_use_bailian_streaming_mp3(self):
        payload = build_tts_payload("你好", "voice_x")
        assert payload["input"] == {"text": "你好"}
        assert payload["task"] == "tts"
        assert payload["parameters"] == {
            "text_type": "PlainText",
            "voice": "voice_x",
            "format": "mp3",
            "sample_rate": 24000,
            "bit_rate": 128,
            "word_timestamp_enabled": False,
            "enable_markdown_filter": False,
        }

    def test_lesson_hq_instruction_and_ssml(self):
        payload = build_tts_payload(
            "文本<&",
            "v",
            sample_rate=48000,
            bit_rate=160000,
            context_text="  用轻松的语气,像和朋友聊天一样  ",
            section_id="sid-1",
            tail_silence_ms=300,
            filter_markdown=True,
        )
        params = payload["parameters"]
        assert params["sample_rate"] == 48000 and params["bit_rate"] == 160
        assert params["instruction"] == "用轻松的语气,像和朋友聊天一样"
        assert params["enable_ssml"] is True and params["enable_markdown_filter"] is True
        assert payload["input"]["text"] == '<speak>文本&lt;&amp;<break time="300ms"/></speak>'
        assert params["seed"] == build_tts_payload("other", "v", section_id="sid-1")["parameters"]["seed"]

    def test_direction_is_bounded_and_blank_is_ignored(self):
        assert (
            build_tts_payload("t", "v", context_text="长" * 200)["parameters"]["instruction"]
            == "长" * MAX_CONTEXT_TEXT_CHARS
        )
        assert "instruction" not in build_tts_payload("t", "v", context_text="  ")["parameters"]

    def test_blank_voice_uses_configured_default(self, monkeypatch):
        from app.core.config import get_settings

        monkeypatch.setattr(get_settings(), "voice_default", "longanhuan_v3.1")
        for value in ("", "  "):
            assert build_tts_payload("t", value)["parameters"]["voice"] == "longanhuan_v3.1"
        assert build_tts_payload("t", "xunanchuan_v3.1")["parameters"]["voice"] == "xunanchuan_v3.1"


class TestNormalizeSubtitleSentence:
    def test_happy_path(self):
        sentence = {
            "text": " 你好世界 ",
            "phonemes": [],
            "words": [
                {"word": "你", "begin_time": 100, "end_time": 300, "confidence": 0.9},
                {"word": "好世界", "begin_time": 300, "end_time": 900, "confidence": 0.8},
            ],
        }
        assert normalize_subtitle_sentence(sentence) == {"text": "你好世界", "start": 0.1, "end": 0.9}

    def test_missing_words_or_text_returns_none(self):
        assert normalize_subtitle_sentence({"text": "x", "words": []}) is None
        assert normalize_subtitle_sentence({"text": "", "words": [{"begin_time": 0, "end_time": 1}]}) is None
        assert normalize_subtitle_sentence({}) is None
        # words 存在但无有效时间戳
        assert normalize_subtitle_sentence({"text": "x", "words": [{"word": "x"}]}) is None


class TestNormalizeSectionParams:
    def test_plain_content_passthrough(self):
        """纯 content 路径原样返回 (不 strip), 与历史行为一致。"""
        params = SectionContentParams(section_index=2, content=" 正文 ")
        idx, content, beats = normalize_section_params(params)
        assert (idx, content, beats) == (2, " 正文 ", [])

    def test_beats_joined_as_canonical_text(self):
        params = SectionBeatsParams(
            section_index=1,
            beats=[
                ScriptBeat(text=" 第一段 ", direction="轻松开场"),
                ScriptBeat(text="第二段", direction=""),
            ],
        )
        idx, content, beats = normalize_section_params(params)
        assert idx == 1
        assert content == "第一段\n\n第二段"
        assert [b.direction for b in beats] == ["轻松开场", ""]

    def test_blank_beats_filtered_then_content_fallback(self):
        params = SectionBeatsParams(section_index=3, content="兜底正文", beats=[ScriptBeat(text="   ")])
        idx, content, beats = normalize_section_params(params)
        assert (idx, content, beats) == (3, "兜底正文", [])

    def test_both_empty(self):
        params = SectionBeatsParams(section_index=4)
        idx, content, beats = normalize_section_params(params)
        assert (idx, content, beats) == (4, "", [])

    def test_lesson_section_defaults(self):
        sec = LessonSection(text="正文")
        assert sec.beats == []


class TestParagraphBeats:
    def test_multi_paragraph_split(self):
        beats = _paragraph_beats("甲段\n\n乙段")
        assert [b.text for b in beats] == ["甲段", "乙段"]
        assert all(b.direction == "" for b in beats)

    def test_irregular_blank_lines(self):
        beats = _paragraph_beats("甲\n\n\n  \n乙\n\n丙")
        assert [b.text for b in beats] == ["甲", "乙", "丙"]

    def test_single_paragraph_returns_empty(self):
        """单段不拆 (合成侧维持整节单次调用)。"""
        assert _paragraph_beats("只有一段") == []
        assert _paragraph_beats("") == []

    def test_paragraphs_trimmed(self):
        beats = _paragraph_beats("  甲  \n\n  乙  ")
        assert [b.text for b in beats] == ["甲", "乙"]


class TestMp3Frames:
    def test_scan_jingle_assets(self):
        """真实资产: 48kHz 帧扫描, 与 CBR 字节估算一致 (<0.1s)。"""
        for j in get_jingles():
            scan = scan_mp3(j.data)
            assert scan.frames > 100, j.name
            assert scan.sample_rate == 48000, j.name
            assert 2.0 <= scan.duration_seconds <= 6.0, j.name
            assert abs(scan.duration_seconds - len(j.data) * 8 / 160_000) < 0.1, j.name
            # jingle 加载时的精确时长即帧扫描结果
            assert j.duration_seconds == scan.duration_seconds

    def test_scan_garbage_and_empty(self):
        assert scan_mp3(b"").samples == 0
        assert scan_mp3(b"not an mp3 at all").duration_seconds == 0.0
        assert scan_mp3(b"not an mp3").sample_rate is None

    def test_scan_skips_id3v2_header(self):
        j = get_jingles()[0]
        id3 = b"ID3\x04\x00\x00" + bytes([0, 0, 0, 10]) + b"\x00" * 10
        scan = scan_mp3(id3 + j.data)
        assert scan.duration_seconds == pytest.approx(j.duration_seconds, abs=0.05)


class TestLessonTimelineBuilder:
    def test_offsets_sorting_and_serialization(self):
        j = get_jingles()[0]
        b = LessonTimelineBuilder(sample_rate=48000)
        # 开场 jingle gap
        b.add_gap(j.duration_seconds)
        gap = b.position_seconds
        assert gap == pytest.approx(j.duration_seconds, abs=0.001)
        # 乱序字幕 -> 按 start 排序 + 全局偏移
        beat1 = b.add_beat(
            "第一段",
            j.data,
            [
                {"text": "句一", "start": 0.5, "end": 1.5},
                {"text": "句零", "start": 0.0, "end": 0.4},
            ],
        )
        assert beat1["start"] == pytest.approx(gap, abs=0.001)
        assert beat1["end"] == pytest.approx(gap + j.duration_seconds, abs=0.001)
        assert [s["text"] for s in beat1["sentences"]] == ["句零", "句一"]
        assert beat1["sentences"][1]["start"] == pytest.approx(gap + 0.5, abs=0.001)
        assert beat1["sentences"][1]["end"] == pytest.approx(gap + 1.5, abs=0.001)
        # 相邻 beat 首尾相接; 无字幕 -> 段落级兜底
        beat2 = b.add_beat("第二段", j.data, [])
        assert beat2["start"] == pytest.approx(beat1["end"], abs=0.001)
        assert beat2["sentences"] == []
        # gap 推进 (节间 jingle)
        b.add_gap(3.0)
        beat3 = b.add_beat("第三段", j.data, None)
        assert beat3["start"] == pytest.approx(beat2["end"] + 3.0, abs=0.001)
        # 序列化
        doc = b.to_json()
        assert doc["version"] == TIMELINE_VERSION
        assert [x["text"] for x in doc["beats"]] == ["第一段", "第二段", "第三段"]
        assert doc is not b.to_json()  # 每次新 dict (SQLAlchemy 变更检测友好)

    def test_zero_gap_noop(self):
        b = LessonTimelineBuilder(sample_rate=48000)
        b.add_gap(0.0)
        b.add_gap(-1.0)
        assert b.position_seconds == 0.0
