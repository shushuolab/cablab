"""百炼实时 ASR：16kHz PCM 输入，按句修订并输出累计全文。"""

import asyncio
import io
import wave
from collections.abc import AsyncGenerator
from uuid import uuid4

import websockets

from app.core.config import get_settings
from app.services.bailian_speech import (
    close_speech_socket,
    parse_event,
    speech_api_key,
    speech_websocket_url,
    task_message,
)

DEFAULT_SAMPLE_RATE = 16000


class AsrClient:
    def __init__(self, api_key: str | None = None, *, model: str | None = None):
        self.api_key = api_key
        self.model = model or get_settings().voice_asr_model
        self.task_id = uuid4().hex
        self.ws = None
        self._sentences: dict[int, str] = {}
        self._latest = ""
        self._finished = False

    async def connect(self, url: str | None = None) -> None:
        if self.ws is not None:
            await self.close()
        self.task_id = uuid4().hex
        self._sentences.clear()
        self._latest = ""
        self._finished = False
        key = self.api_key if self.api_key is not None else speech_api_key()
        if not key:
            raise ValueError("未配置百炼语音 API Key")
        self.ws = await websockets.connect(
            url or speech_websocket_url(), additional_headers={"Authorization": f"Bearer {key}"}, open_timeout=10
        )

    async def send_config(self) -> None:
        await self.ws.send(
            task_message(
                "run-task",
                self.task_id,
                {
                    "task_group": "audio",
                    "task": "asr",
                    "function": "recognition",
                    "model": self.model,
                    "parameters": {"format": "pcm", "sample_rate": DEFAULT_SAMPLE_RATE},
                    "input": {},
                },
            )
        )
        async with asyncio.timeout(10):
            frame = await self.ws.recv()
            if not isinstance(frame, str) or parse_event(frame, self.task_id)[0] != "task-started":
                raise RuntimeError("百炼语音识别任务未正常启动")

    async def send_chunk(self, chunk: bytes, is_last: bool = False) -> None:
        if chunk:
            await self.ws.send(chunk)
        if is_last:
            await self.ws.send(task_message("finish-task", self.task_id, {"input": {}}))

    async def send_audio(self, audio_data: bytes, segment_duration_ms: int = 100) -> None:
        """完整 WAV 或原始 PCM；浏览器实时输入直接使用 send_chunk。"""
        if audio_data.startswith(b"RIFF"):
            with wave.open(io.BytesIO(audio_data), "rb") as audio:
                if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, DEFAULT_SAMPLE_RATE):
                    raise ValueError("语音识别需要 16kHz 单声道 16-bit PCM")
                audio_data = audio.readframes(audio.getnframes())
        chunk_size = DEFAULT_SAMPLE_RATE * 2 * segment_duration_ms // 1000
        for offset in range(0, len(audio_data), chunk_size):
            await self.send_chunk(audio_data[offset : offset + chunk_size])
            await asyncio.sleep(segment_duration_ms / 1000)
        await self.send_chunk(b"", is_last=True)

    def _snapshot(self, payload: dict) -> str:
        output = payload.get("output") or {}
        sentence = output.get("sentence") or {}
        identity, text = sentence.get("sentence_id"), sentence.get("text")
        if isinstance(identity, int) and isinstance(text, str):
            if text:
                self._sentences[identity] = text
            current = "".join(self._sentences[key] for key in sorted(self._sentences))
            stash = sentence.get("stash") or output.get("stash") or {}
            if stash.get("sentence_id") not in self._sentences and isinstance(stash.get("text"), str):
                current += stash["text"]
            return current or self._latest
        return output.get("text") or self._latest

    async def recv_results(self, *, require_final: bool = False) -> AsyncGenerator[str, None]:
        async for frame in self.ws:
            if not isinstance(frame, str):
                raise RuntimeError("百炼语音识别返回了无效响应")
            event, payload = parse_event(frame, self.task_id)
            if event == "result-generated":
                self._latest = self._snapshot(payload)
                yield self._latest
            elif event == "task-finished":
                self._finished = True
                break
        if require_final and not self._finished:
            raise RuntimeError("ASR stream closed before final result")

    async def close(self) -> None:
        ws, self.ws = self.ws, None
        await close_speech_socket(ws, self.task_id, cancel=not self._finished)

    async def recognize(self, audio_data: bytes, url: str | None = None) -> str:
        try:
            await self.connect(url)
            await self.send_config()
            receiver = asyncio.create_task(self._collect())
            try:
                await self.send_audio(audio_data)
                return await receiver
            finally:
                if not receiver.done():
                    receiver.cancel()
                await asyncio.gather(receiver, return_exceptions=True)
        finally:
            await self.close()

    async def _collect(self) -> str:
        async with asyncio.timeout(80):
            async for _text in self.recv_results(require_final=True):
                pass
        return self._latest
