"""Bailian speech compatibility, ownership-independent wire protocol and cleanup."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from app.core.config import Settings, get_settings
from app.services import asr_client, bailian_speech, tts_client
from app.services.jingles import get_jingles
from app.utils.mp3_frames import scan_mp3

from tests.mock_speech import event, socket


def test_blank_legacy_voice_configuration_uses_bailian_defaults():
    settings = Settings(_env_file=None, voice_asr_model="", voice_tts_model="", lesson_tts_model="", voice_default="")
    assert settings.voice_asr_model == "qwen-audio-3.1-asr-flash-streaming"
    assert settings.voice_tts_model == "qwen-audio-3.1-tts-flash"
    assert settings.lesson_tts_model == "qwen-audio-3.1-tts-plus"
    assert settings.voice_default == "xunanchuan_v3.1"


def test_unified_voice_setting_accepts_legacy_config(monkeypatch, tmp_path):
    monkeypatch.delenv("VOICE_DEFAULT", raising=False)
    monkeypatch.delenv("LESSON_RESERVED_VOICE", raising=False)
    env_file = tmp_path / ".env"
    legacy = "LESSON_RESERVED_VOICE=legacy-voice\n"
    env_file.write_text(legacy, encoding="utf-8")
    assert Settings(_env_file=env_file).voice_default == "legacy-voice"

    env_file.write_text(legacy + "VOICE_DEFAULT=shared-voice\n", encoding="utf-8")
    settings = Settings(_env_file=env_file)
    monkeypatch.setattr(bailian_speech, "get_settings", lambda: settings)
    assert bailian_speech.speech_voice() == "shared-voice"


def test_speech_reuses_bailian_key_and_never_forwards_another_provider_key(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "voice_model_api_key", "")
    monkeypatch.setattr(settings, "ai_api_key", "fixture-key")
    monkeypatch.setattr(settings, "ai_base_url", "https://dashscope.aliyuncs.com/compatible-mode/v1")
    assert bailian_speech.speech_api_key() == "fixture-key"
    assert bailian_speech.speech_websocket_url() == "wss://dashscope.aliyuncs.com/api-ws/v1/inference"
    monkeypatch.setattr(settings, "voice_model_base_url", "https://different-provider.invalid/api/v1")
    assert bailian_speech.speech_api_key() == ""
    monkeypatch.setattr(settings, "voice_model_base_url", "")
    monkeypatch.setattr(settings, "ai_base_url", "https://other-provider.invalid/v1")
    assert bailian_speech.speech_api_key() == ""


def test_workspace_and_explicit_speech_configuration(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "voice_model_api_key", "speech-fixture-key")
    monkeypatch.setattr(settings, "voice_model_base_url", "https://workspace.cn-beijing.maas.aliyuncs.com/api/v1")
    assert bailian_speech.speech_api_key() == "speech-fixture-key"
    assert bailian_speech.speech_websocket_url() == "wss://workspace.cn-beijing.maas.aliyuncs.com/api-ws/v1/inference"
    monkeypatch.setattr(settings, "voice_model_base_url", "http://provider.invalid/api/v1")
    with pytest.raises(ValueError):
        bailian_speech.speech_websocket_url()


@pytest.mark.asyncio
async def test_asr_revises_each_sentence_and_keeps_intentional_repetition(monkeypatch):
    frames = [
        event("result-generated", output={"sentence": {"sentence_id": 1, "text": "旧识别"}}),
        event(
            "result-generated",
            output={
                "sentence": {
                    "sentence_id": 1,
                    "text": "正确。",
                    "sentence_end": True,
                    "stash": {"sentence_id": 2, "text": "下一句"},
                }
            },
        ),
        event("result-generated", output={"sentence": {"sentence_id": 2, "text": "正确。", "sentence_end": True}}),
        event("task-finished"),
    ]
    connection = socket(monkeypatch, asr_client, frames)
    client = asr_client.AsrClient("fixture-key")
    await client.connect()
    assert [text async for text in client.recv_results(require_final=True)] == [
        "旧识别",
        "正确。下一句",
        "正确。正确。",
    ]
    await client.close()
    connection.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_tts_waits_for_task_finish_and_emits_subtitle_only_once(monkeypatch):
    sentence = {"index": 0, "words": [{"text": "你好", "begin_time": 100, "end_time": 900}]}
    connection = socket(
        monkeypatch,
        tts_client,
        [
            event("task-started"),
            b"audio",
            event("result-generated", output={"type": "sentence-synthesis", "sentence": sentence}),
            event("result-generated", output={"type": "sentence-end", "sentence": sentence}),
            event("result-generated", output={"type": "sentence-end", "sentence": sentence}),
            event("task-finished"),
        ],
    )
    subtitles = []
    assert [chunk async for chunk in tts_client.bailian_tts_stream("你好", "voice", subtitles_out=subtitles)] == [
        b"audio"
    ]
    assert subtitles == [{"text": "你好", "start": 0.1, "end": 0.9}]
    connection.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_lesson_audio_is_validated_before_delivery(monkeypatch):
    audio = get_jingles()[0].data
    assert scan_mp3(audio).bit_rates == (160000,)
    connection = socket(monkeypatch, tts_client, [event("task-started"), audio, event("task-finished")])
    received = [
        chunk async for chunk in tts_client.bailian_tts_stream("hello", "voice", sample_rate=48000, bit_rate=160000)
    ]
    assert scan_mp3(b"".join(received)).sample_rates == (48000,)
    params = json.loads(connection.send.await_args_list[0].args[0])["payload"]["parameters"]
    assert params["bit_rate"] == 160
    socket(monkeypatch, tts_client, [event("task-started"), audio, event("task-finished")])
    with pytest.raises(RuntimeError, match="编码参数"):
        await anext(tts_client.bailian_tts_stream("hello", "voice", sample_rate=24000, bit_rate=160000))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "frames",
    [
        [event("task-started"), b"audio"],
        [event("task-started"), event("task-finished")],
        [b"audio", event("task-finished")],
        [event("task-started"), event("task-started")],
        [event("task-failed")],
    ],
)
async def test_invalid_tts_stream_never_reports_success(monkeypatch, frames):
    connection = socket(monkeypatch, tts_client, frames)
    with pytest.raises(RuntimeError):
        async for _ in tts_client.bailian_tts_stream("hello", "voice"):
            pass
    connection.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancel_sends_cancel_directive_and_closes_socket(monkeypatch):
    connection = socket(monkeypatch, tts_client, [event("task-started"), b"audio"])
    stream = tts_client.bailian_tts_stream("hello", "voice")
    assert await anext(stream) == b"audio"
    await stream.aclose()
    last = json.loads(connection.send.await_args_list[-1].args[0])
    assert last["payload"]["input"] == {"directive": "cancel"}
    connection.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_repeated_cancellation_cannot_interrupt_socket_release():
    entered, release = asyncio.Event(), asyncio.Event()

    async def close():
        entered.set()
        await release.wait()

    ws = SimpleNamespace(send=AsyncMock(), close=AsyncMock(side_effect=close))
    task = asyncio.create_task(bailian_speech.close_speech_socket(ws, "task", cancel=True))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    ws.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_provider_failure_does_not_echo_secret_or_user_text():
    frame = json.dumps({"header": {"event": "task-failed", "error_message": "private-input fixture-key"}})
    with pytest.raises(RuntimeError) as error:
        bailian_speech.parse_event(frame, "task")
    assert "private-input" not in str(error.value) and "fixture-key" not in str(error.value)
