"""语音字幕的协议与增量转发测试; 不触库, 不调用真实 TTS。"""

import base64
import json

import pytest
from app.core.config import get_settings
from app.services import tts_client, voice_chat_audio


@pytest.mark.asyncio
@pytest.mark.parametrize("collect", [False, True])
async def test_tts_subtitle_callback_is_incremental_and_preserves_lesson_collection(monkeypatch, collect):
    from tests.mock_speech import event, socket

    sentence = {"text": "你好世界", "words": [{"begin_time": 100, "end_time": 1200}]}
    connection = socket(
        monkeypatch,
        tts_client,
        [
            event("task-started"),
            b"first",
            event("result-generated", output={"type": "sentence-end", "sentence": sentence}),
            b"second",
            event("task-finished"),
        ],
    )
    received = []
    collected = [] if collect else None

    async def subtitle(value):
        received.append(("subtitle", value))

    async for audio in tts_client.bailian_tts_stream(
        "你好世界", "voice", subtitles_out=collected, on_subtitle=subtitle
    ):
        received.append(("audio", audio))
    normalized = {"text": "你好世界", "start": 0.1, "end": 1.2}
    assert received == [("audio", b"first"), ("subtitle", normalized), ("audio", b"second")]
    assert collected == ([normalized] if collect else None)
    params = json.loads(connection.send.await_args_list[0].args[0])["payload"]["parameters"]
    assert params["format"] == "mp3" and params["sample_rate"] == 24000
    assert params["word_timestamp_enabled"] is True
    assert "instruction" not in params
    connection.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_voice_protocol_forwards_late_subtitles_before_audio_end(monkeypatch):
    monkeypatch.setattr(get_settings(), "voice_default", "configured-conversation-voice")
    sentence = {"text": "第二句", "start": 1.0, "end": 2.0}
    sent = []

    async def fake_tts(text, voice_type, **kwargs):
        assert (text, voice_type) == ("完整回复", "configured-conversation-voice")
        assert kwargs["filter_markdown"] is True
        yield b"a" * 32768
        await kwargs["on_subtitle"](sentence)
        yield b"tail"

    async def send(message):
        sent.append(message)

    monkeypatch.setattr(voice_chat_audio, "stream_speech", fake_tts)
    assert await voice_chat_audio.stream_voice_reply("完整回复", send) == (2, 32772)
    assert [message["type"] for message in sent] == ["audio_chunk", "subtitle", "audio_chunk", "audio_end"]
    assert sent[1]["data"] == sentence
    assert b"".join(base64.b64decode(m["data"]) for m in sent if m["type"] == "audio_chunk") == b"a" * 32768 + b"tail"


@pytest.mark.asyncio
async def test_voice_protocol_does_not_signal_completion_after_tts_failure(monkeypatch):
    sent = []

    async def fake_tts(*_args, **_kwargs):
        yield b"a" * 32768
        raise RuntimeError("tts failed")

    async def send(message):
        sent.append(message)

    monkeypatch.setattr(voice_chat_audio, "stream_speech", fake_tts)
    with pytest.raises(RuntimeError, match="tts failed"):
        await voice_chat_audio.stream_voice_reply("reply", send)
    assert [message["type"] for message in sent] == ["audio_chunk"]


@pytest.mark.parametrize("start,end", [(-1, 1), (1, 1), (2, 1), (float("nan"), 2), (0, float("inf"))])
def test_invalid_subtitle_times_are_ignored(start, end):
    assert (
        tts_client.normalize_subtitle_sentence({"text": "无效字幕", "words": [{"begin_time": start, "end_time": end}]})
        is None
    )
