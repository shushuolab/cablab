"""累计 ASR 响应必须覆盖旧结果，不能把中间结果拼入用户消息。"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from app.api.v1 import voice_chat_ws
from app.services import asr_client

CASES = [
    pytest.param(["你好。"], "你好。", id="single-result"),
    pytest.param(
        ["缓存效率。"] * 65 + ["缓存效率。还有相邻内存。"], "缓存效率。还有相邻内存。", id="repeated-snapshots"
    ),
    pytest.param(["你好", "你好世界。", "你好世界。下一句。"], "你好世界。下一句。", id="growing-full-text"),
    pytest.param(["内存可以刷新到磁盘。", "内存可以写入磁盘。"], "内存可以写入磁盘。", id="revised-text"),
    pytest.param(["一段很长的误识别内容。", "修正。"], "修正。", id="shorter-correction"),
    pytest.param(["你好。", "你好。你好。"], "你好。你好。", id="intentional-repetition"),
    pytest.param(["你好。", ""], "你好。", id="empty-terminal-result"),
    pytest.param(["", ""], "", id="silence"),
]


def response_frame(text, sequence=0, *, last=False):
    if last:
        return json.dumps({"header": {"event": "task-finished"}, "payload": {}})
    return json.dumps({"header": {"event": "result-generated"}, "payload": {"output": {"text": text}}})


@pytest.fixture
def mock_asr_socket(monkeypatch):
    """使用真实协议解析与结果接收代码，不连接外部识别服务。"""

    def install(texts):
        class Socket:
            send = AsyncMock()
            close = AsyncMock()

            async def recv(self):
                return json.dumps({"header": {"event": "task-started"}, "payload": {}})

            async def __aiter__(self):
                for index, text in enumerate(texts):
                    yield response_frame(text, index)
                yield response_frame("", last=True)

        socket = Socket()
        monkeypatch.setattr(asr_client.websockets, "connect", AsyncMock(return_value=socket))
        monkeypatch.setattr(asr_client, "speech_api_key", lambda: "test-key")
        return socket

    return install


@pytest.mark.asyncio
async def test_asr_requests_raw_pcm_and_waits_for_start(mock_asr_socket):
    socket = mock_asr_socket([])
    client = asr_client.AsrClient("test-key")
    await client.connect()
    await client.send_config()
    payload = json.loads(socket.send.await_args_list[0].args[0])["payload"]
    assert payload["parameters"] == {"format": "pcm", "sample_rate": 16000}
    await client.close()


@pytest.mark.asyncio
async def test_strict_stream_rejects_partial_text_without_a_terminal_packet():
    class Socket:
        async def __aiter__(self):
            yield response_frame("尚未完成", 1)

    client = asr_client.AsrClient("test-key")
    client.ws = Socket()
    results = client.recv_results(require_final=True)
    assert await anext(results) == "尚未完成"
    with pytest.raises(RuntimeError, match="before final"):
        await anext(results)


@pytest.mark.asyncio
@pytest.mark.parametrize("texts, expected", CASES)
async def test_recognize_returns_latest_full_text(monkeypatch, mock_asr_socket, texts, expected):
    socket = mock_asr_socket(texts)
    client = asr_client.AsrClient("test-key")
    monkeypatch.setattr(client, "send_audio", AsyncMock())
    assert await client.recognize(b"test-wav") == expected
    socket.close.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("texts, expected", CASES)
async def test_voice_turn_displays_saves_and_sends_latest_full_text(monkeypatch, mock_asr_socket, texts, expected):
    socket = mock_asr_socket(texts)
    websocket = SimpleNamespace(
        receive_text=AsyncMock(return_value=json.dumps({"type": "audio_end"})),
        send_json=AsyncMock(),
    )
    db = AsyncMock()
    db.__aenter__.return_value = db
    monkeypatch.setattr(voice_chat_ws, "async_session_factory", lambda: db)
    monkeypatch.setattr(voice_chat_ws.generation_jobs, "lock", AsyncMock())
    monkeypatch.setattr(voice_chat_ws.generation_jobs, "finalize", AsyncMock())
    persist = AsyncMock()
    monkeypatch.setattr(voice_chat_ws, "persist_voice_reply", persist)
    save = AsyncMock()
    llm = AsyncMock(return_value="测试回复")
    monkeypatch.setattr(voice_chat_ws, "append_voice_chat_message", save)
    monkeypatch.setattr(voice_chat_ws, "_chat_with_llm", llm)
    monkeypatch.setattr(voice_chat_ws, "stream_voice_reply", AsyncMock(return_value=(0, 0)))
    session_id, user_id = uuid4(), uuid4()
    history = []
    await voice_chat_ws._process_voice_turn(
        websocket,
        b"pcm",
        history,
        user_id,
        turn_index=1,
        chat_session_id=session_id,
        operation_db=db,
        operation_id=uuid4(),
    )
    messages = [call.args[0] for call in websocket.send_json.await_args_list]
    assert [message for message in messages if message["type"] == "asr_text"] == [
        {"type": "asr_text", "data": expected}
    ]
    socket.close.assert_awaited_once()
    if expected:
        assert save.await_args_list[0].args == (session_id, 1, "user", expected)
        assert save.await_count == 1
        persist.assert_awaited_once_with(db, session_id, 1, "测试回复")
        assert history[0] == {"role": "user", "content": expected}
        llm.assert_awaited_once_with(history, user_id, "buddy", kp_id=None, evidence_snapshot=None)
    else:
        save.assert_not_awaited()
        llm.assert_not_awaited()
        assert history == []
        assert any(message["type"] == "no_audio" for message in messages)
