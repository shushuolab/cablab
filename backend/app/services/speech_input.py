"""公共文字输入的单次流式转写，不创建语音对话或调用 LLM/TTS。"""

import asyncio
import contextlib
import json

from fastapi import WebSocket, WebSocketDisconnect

from app.services.asr_client import AsrClient

MAX_AUDIO_BYTES = 65 * 32000


async def transcribe_input(websocket: WebSocket, client: AsrClient, *, on_result=None, on_audio=None) -> bool:
    """接收 16kHz 单声道 PCM，只有正常结束且收到 ASR 终包才返回 final。"""
    latest = ""
    size = 0
    tasks: list[asyncio.Task] = []

    async def collect() -> None:
        nonlocal latest
        async for text in client.recv_results(require_final=True):
            if len(text) > 8000:
                raise ValueError("语音内容过长，请分段输入")
            if text != latest:
                latest = text  # 每包是累计全文，包括对前文的修正，不能拼接。
                await websocket.send_json({"type": "partial", "text": text})

    async def receive() -> bool:
        nonlocal size
        while True:
            message = await asyncio.wait_for(websocket.receive(), timeout=15)
            if message["type"] == "websocket.disconnect":
                raise WebSocketDisconnect(message.get("code", 1000))
            chunk = message.get("bytes")
            if chunk is not None:
                if not chunk or len(chunk) > 65536 or len(chunk) % 2:
                    raise ValueError("录音数据无效，请重试")
                if size + len(chunk) > MAX_AUDIO_BYTES:
                    raise ValueError("录音时间过长，请分段输入")
                if size == 0 and on_audio is not None:
                    await on_audio()
                await client.send_chunk(chunk)
                size += len(chunk)
                continue
            raw = message.get("text", "")
            if len(raw) > 128:
                raise ValueError("录音指令无效")
            command = json.loads(raw).get("type")
            if command == "cancel":
                return False
            if command == "end":
                if size:
                    await client.send_chunk(b"", is_last=True)
                return True
            raise ValueError("录音指令无效")

    try:
        async with asyncio.timeout(80):
            await client.connect()
            await asyncio.wait_for(client.send_config(), timeout=10)
            await websocket.send_json({"type": "ready"})
            receiving = asyncio.create_task(receive())
            collecting = asyncio.create_task(collect())
            tasks = [receiving, collecting]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if collecting in done:
                collecting.result()  # 识别错误立即终止，不把中间结果当成最终文本。
            if not await receiving:
                return False
            if size:
                await asyncio.wait_for(collecting, timeout=12)
            if on_result is not None:
                await on_result(latest.strip() if size else "")
            await websocket.send_json({"type": "final", "text": latest if size else ""})
            return bool(latest.strip())
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        with contextlib.suppress(Exception):
            await client.close()
