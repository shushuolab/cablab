"""使用实例配置的音色，实时转发语音回复的音频和句级字幕。"""

import base64
from collections.abc import Awaitable, Callable

from app.services.bailian_speech import speech_voice
from app.services.tts import stream_speech


async def stream_voice_reply(text: str, send: Callable[[dict], Awaitable[None]]) -> tuple[int, int]:
    """字幕到达即发送，音频使用 4KB 缓冲；完成事件始终在全部音频与字幕之后。"""
    buf = bytearray()
    flush_count = 0
    sent_bytes = 0

    async def flush() -> None:
        nonlocal flush_count, sent_bytes
        if not buf:
            return
        await send({"type": "audio_chunk", "data": base64.b64encode(buf).decode()})
        flush_count += 1
        sent_bytes += len(buf)
        buf.clear()

    async def subtitle(sentence: dict) -> None:
        await send({"type": "subtitle", "data": sentence})

    async for chunk in stream_speech(text, speech_voice(), filter_markdown=True, on_subtitle=subtitle):
        buf.extend(chunk)
        if len(buf) >= 4 * 1024:
            await flush()
    await flush()
    await send({"type": "audio_end"})
    return flush_count, sent_bytes
