"""百炼 WebSocket TTS：流式 MP3、句级字幕和分段演绎。"""

import asyncio
import hashlib
import math
from collections.abc import Awaitable, Callable
from uuid import uuid4
from xml.sax.saxutils import escape

import websockets

from app.core.config import get_settings
from app.services.bailian_speech import (
    close_speech_socket,
    parse_event,
    speech_api_key,
    speech_voice,
    speech_websocket_url,
    task_message,
)
from app.utils.mp3_frames import scan_mp3, strip_id3_tags

MAX_CONTEXT_TEXT_CHARS = 60


def normalize_subtitle_sentence(sentence: dict, text: str = "") -> dict | None:
    words = sentence.get("words") or []
    text = text.strip() or sentence.get("text", "").strip() or "".join(word.get("text", "") for word in words)
    starts = [word["begin_time"] for word in words if isinstance(word.get("begin_time"), (int, float))]
    ends = [word["end_time"] for word in words if isinstance(word.get("end_time"), (int, float))]
    if not text or not starts or not ends:
        return None
    start, end = min(starts) / 1000, max(ends) / 1000
    if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end <= start:
        return None
    return {"text": text, "start": start, "end": end}


def build_tts_payload(
    text: str,
    voice_type: str,
    *,
    model: str | None = None,
    sample_rate: int = 24000,
    bit_rate: int | None = None,
    context_text: str | None = None,
    section_id: str | None = None,
    tail_silence_ms: int | None = None,
    filter_markdown: bool = False,
    enable_subtitle: bool = False,
) -> dict:
    parameters = {
        "text_type": "PlainText",
        "voice": voice_type.strip() or speech_voice(),
        "format": "mp3",
        "sample_rate": sample_rate,
        "bit_rate": (bit_rate or 128000) // 1000,
        "word_timestamp_enabled": enable_subtitle,
        "enable_markdown_filter": filter_markdown,
    }
    if context_text and context_text.strip():
        parameters["instruction"] = context_text.strip()[:MAX_CONTEXT_TEXT_CHARS]
    if section_id:
        # 同节使用稳定 seed，演绎指令逐段显式传递。
        parameters["seed"] = int.from_bytes(hashlib.sha256(section_id.encode()).digest()[:2])
    if tail_silence_ms and tail_silence_ms > 0:
        text = f'<speak>{escape(text)}<break time="{tail_silence_ms}ms"/></speak>'
        parameters["enable_ssml"] = True
    return {
        "task_group": "audio",
        "task": "tts",
        "function": "SpeechSynthesizer",
        "model": model or get_settings().voice_tts_model,
        "parameters": parameters,
        "input": {"text": text},
    }


async def bailian_tts_stream(
    text: str,
    voice_type: str,
    *,
    model: str | None = None,
    sample_rate: int = 24000,
    bit_rate: int | None = None,
    context_text: str | None = None,
    section_id: str | None = None,
    tail_silence_ms: int | None = None,
    filter_markdown: bool = False,
    subtitles_out: list[dict] | None = None,
    on_subtitle: Callable[[dict], Awaitable[None]] | None = None,
):
    key = speech_api_key()
    if not key:
        raise ValueError("未配置百炼语音 API Key")
    payload = build_tts_payload(
        text,
        voice_type,
        model=model,
        sample_rate=sample_rate,
        bit_rate=bit_rate,
        context_text=context_text,
        section_id=section_id,
        tail_silence_ms=tail_silence_ms,
        filter_markdown=filter_markdown,
        enable_subtitle=subtitles_out is not None or on_subtitle is not None,
    )
    spoken = payload.pop("input")["text"]
    payload["input"] = {}
    task_id = uuid4().hex
    ws = None
    completed = False
    total_bytes = 0
    # 课堂在段完成后追加音频；先校验全部帧，再交付，防止不兼容编码污染已有文件。
    buffered: list[bytes] = []
    pending_sentences: dict[int, dict] = {}
    emitted: set[int] = set()
    started = False

    async def emit(index: int) -> None:
        if index in emitted or index not in pending_sentences:
            return
        value = pending_sentences[index]
        emitted.add(index)
        if subtitles_out is not None:
            subtitles_out.append(value)
        if on_subtitle is not None:
            await on_subtitle(value)

    try:
        async with asyncio.timeout(120):
            ws = await websockets.connect(
                speech_websocket_url(), additional_headers={"Authorization": f"Bearer {key}"}, open_timeout=10
            )
            await ws.send(task_message("run-task", task_id, payload))
            async for frame in ws:
                if isinstance(frame, bytes):
                    if not started:
                        raise RuntimeError("百炼语音任务尚未启动便返回了音频")
                    total_bytes += len(frame)
                    if bit_rate is not None:
                        buffered.append(frame)
                    else:
                        yield frame
                    continue
                event, response = parse_event(frame, task_id)
                if event == "task-started":
                    if started:
                        raise RuntimeError("百炼语音任务重复启动")
                    started = True
                    await ws.send(task_message("continue-task", task_id, {"input": {"text": spoken}}))
                    await ws.send(task_message("finish-task", task_id, {"input": {}}))
                output = response.get("output") or {}
                sentence = output.get("sentence") or {}
                index = sentence.get("index", 0)
                value = normalize_subtitle_sentence(sentence, output.get("original_text") or "")
                if value is not None:
                    pending_sentences[index] = value
                if output.get("type") == "sentence-end":
                    await emit(index)
                if event == "task-finished":
                    for index in sorted(pending_sentences):
                        await emit(index)
                    completed = True
                    break
            if not completed or not total_bytes:
                raise RuntimeError("百炼语音合成未完整返回音频")
            if buffered:
                audio = strip_id3_tags(b"".join(buffered))
                scan = scan_mp3(audio)
                if scan.sample_rates != (sample_rate,) or scan.bit_rates != (bit_rate,) or scan.channels != (1,):
                    raise RuntimeError("百炼课堂音频编码参数不匹配，未追加到课堂文件")
                yield audio
    finally:
        await close_speech_socket(ws, task_id, cancel=not completed)
