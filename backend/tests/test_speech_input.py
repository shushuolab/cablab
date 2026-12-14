"""公共输入转写：正常终包、纠错快照、取消、失败与资源释放。"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from app.services.speech_input import transcribe_input


class Recognizer:
    def __init__(self, snapshots=(), failure=None):
        self.snapshots = snapshots
        self.failure = failure
        self.queue = asyncio.Queue()
        self.sent = []
        self.connect = AsyncMock()
        self.send_config = AsyncMock()
        self.close = AsyncMock()

    async def send_chunk(self, chunk, is_last=False):
        self.sent.append((chunk, is_last))
        if is_last:
            for text in self.snapshots:
                await self.queue.put(text)
            await self.queue.put(self.failure or None)

    async def recv_results(self, *, require_final=False):
        assert require_final
        while True:
            result = await self.queue.get()
            if isinstance(result, Exception):
                raise result
            if result is None:
                return
            yield result


def socket(*messages):
    queue = asyncio.Queue()
    for message in messages:
        queue.put_nowait(message)
    return SimpleNamespace(receive=queue.get, send_json=AsyncMock())


def command(kind):
    return {"type": "websocket.receive", "text": json.dumps({"type": kind})}


@pytest.mark.asyncio
async def test_only_final_corrected_snapshot_is_submitted():
    recognizer = Recognizer(["分母是A", "分母是B", "分母是B"])
    ws = socket({"type": "websocket.receive", "bytes": b"\0\0" * 3200}, command("end"))
    await transcribe_input(ws, recognizer)
    events = [call.args[0] for call in ws.send_json.await_args_list]
    assert events == [
        {"type": "ready"},
        {"type": "partial", "text": "分母是A"},
        {"type": "partial", "text": "分母是B"},
        {"type": "final", "text": "分母是B"},
    ]
    assert recognizer.sent[0][0] == b"\0\0" * 3200
    assert recognizer.sent[-1] == (b"", True)
    recognizer.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancel_never_submits_or_finalizes_audio():
    recognizer = Recognizer(["不应发送"])
    ws = socket({"type": "websocket.receive", "bytes": b"\0\0"}, command("cancel"))
    await transcribe_input(ws, recognizer)
    assert [call.args[0] for call in ws.send_json.await_args_list] == [{"type": "ready"}]
    assert not any(last for _, last in recognizer.sent)
    recognizer.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_missing_audio_returns_empty_result_and_closes_provider():
    recognizer = Recognizer()
    ws = socket(command("end"))
    await transcribe_input(ws, recognizer)
    assert ws.send_json.await_args_list[-1].args[0] == {"type": "final", "text": ""}
    assert recognizer.sent == []
    recognizer.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_provider_failure_does_not_submit_partial_text():
    recognizer = Recognizer(["不完整"], RuntimeError("provider failure"))
    ws = socket({"type": "websocket.receive", "bytes": b"\0\0"}, command("end"))
    with pytest.raises(RuntimeError):
        await transcribe_input(ws, recognizer)
    assert not any(call.args[0]["type"] == "final" for call in ws.send_json.await_args_list)
    recognizer.close.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("chunk", [b"odd", b"\0" * 65538, b""])
async def test_invalid_pcm_is_rejected_and_provider_is_closed(chunk):
    recognizer = Recognizer()
    with pytest.raises(ValueError):
        await transcribe_input(socket({"type": "websocket.receive", "bytes": chunk}), recognizer)
    recognizer.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_audio_size_is_bounded(monkeypatch):
    monkeypatch.setattr("app.services.speech_input.MAX_AUDIO_BYTES", 2)
    recognizer = Recognizer()
    with pytest.raises(ValueError, match="时间过长"):
        await transcribe_input(socket({"type": "websocket.receive", "bytes": b"\0" * 4}), recognizer)
    recognizer.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_handshake_requires_authentication_before_provider_access(monkeypatch):
    from app.api.v1 import speech_input

    db = AsyncMock()
    monkeypatch.setattr(speech_input, "async_session_factory", lambda: db)
    auth = AsyncMock(return_value=None)
    monkeypatch.setattr(speech_input, "get_current_user_ws", auth)
    ws = SimpleNamespace(accept=AsyncMock(), close=AsyncMock())
    await speech_input.speech_input_ws(ws)
    ws.accept.assert_awaited_once()
    assert ws.close.await_args.kwargs["code"] == 4001
    auth.assert_awaited_once()
