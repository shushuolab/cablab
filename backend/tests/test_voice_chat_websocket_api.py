"""对答如流 WebSocket、录音协议、和对话历史。"""

import asyncio
import base64
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlencode
from uuid import uuid4

import pytest
import pytest_asyncio
from app.api.v1 import voice_chat_ws
from app.core.database import async_session_factory
from app.core.security import create_access_token
from app.main import app
from app.models.generation import GenerationOperation
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.user import User
from app.models.voice_chat import VoiceChatMessage, VoiceChatSession
from app.services import voice_chat_audio
from app.services.account_service import delete_account
from sqlalchemy import select

from tests.mock_provider import text_client
from tests.test_asr_cumulative_text import mock_asr_socket as _mock_asr_socket

mock_asr_socket = _mock_asr_socket
pytestmark = pytest.mark.asyncio


@asynccontextmanager
async def connect(**query):
    """Drive the application's ASGI socket on the database fixture's event loop."""
    path = "/api/v1/ws/voice-chat"
    scope = {
        "type": "websocket",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "scheme": "ws",
        "path": path,
        "root_path": "",
        "query_string": urlencode(query).encode(),
        "headers": [],
        "subprotocols": [],
    }
    client, server = asyncio.Queue(), asyncio.Queue()
    task = asyncio.create_task(app(scope, client.get, server.put))

    async def send(data):
        await client.put({"type": "websocket.receive", "text": json.dumps(data)})

    async def receive():
        return await asyncio.wait_for(server.get(), 5)

    async def receive_json():
        message = await receive()
        assert message["type"] == "websocket.send", message
        return json.loads(message["text"])

    await client.put({"type": "websocket.connect"})
    try:
        yield SimpleNamespace(send=send, receive=receive, receive_json=receive_json)
    finally:
        await client.put({"type": "websocket.disconnect", "code": 1000})
        await asyncio.wait_for(task, 5)


@pytest_asyncio.fixture
async def voice_env(service_models, monkeypatch):
    owner_id, outsider_id, banned_id, outline_id, kp_id = (uuid4() for _ in range(5))
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "voice_default", "configured-conversation-voice")
    async with async_session_factory() as db:
        db.add_all(
            [
                User(
                    password_hash="disabled-test-account",
                    id=user_id,
                    username=f"voice-{user_id.hex[:20]}",
                    nickname="语音测试",
                    is_banned=user_id == banned_id,
                )
                for user_id in (owner_id, outsider_id, banned_id)
            ]
        )
        await db.flush()
        db.add(Outline(id=outline_id, user_id=owner_id, domain="概率论"))
        await db.flush()
        db.add(KnowledgePoint(id=kp_id, outline_id=outline_id, title="条件概率", chapter_index=0, order_index=0))
        await db.commit()

    try:
        yield SimpleNamespace(
            owner_id=owner_id,
            outsider_id=outsider_id,
            banned_id=banned_id,
            query={"token": create_access_token({"sub": str(owner_id)}), "outline_id": outline_id, "kp_id": kp_id},
        )
    finally:
        async with async_session_factory() as db:
            for user_id in (owner_id, outsider_id, banned_id):
                await delete_account(db, await db.get(User, user_id))
            await db.commit()


@pytest.mark.parametrize("identity,code", [("missing", 4001), ("invalid", 4001), ("banned", 4001), ("outsider", 4003)])
async def test_handshake_keeps_private_context_and_creates_no_session(voice_env, identity, code):
    query = dict(voice_env.query)
    if identity == "missing":
        del query["token"]
    elif identity == "invalid":
        query["token"] = "invalid-token"
    else:
        query["token"] = create_access_token({"sub": str(getattr(voice_env, f"{identity}_id"))})
    async with connect(**query) as ws:
        assert (await ws.receive())["code"] == code
    async with async_session_factory() as db:
        assert not await db.scalar(select(VoiceChatSession).where(VoiceChatSession.outline_id == query["outline_id"]))


async def test_five_voice_turns_keep_latest_transcript_and_persist_history(voice_env, monkeypatch, mock_asr_socket):
    socket = mock_asr_socket(["初步识别", "为什么分母会改变？"])
    speech = []
    reply = "因为条件限定了事件的范围。"

    async def stream(text, voice, *, filter_markdown, on_subtitle):
        speech.append((text, voice))
        assert filter_markdown is True
        await on_subtitle({"text": text, "start_ms": 0, "end_ms": 200})
        yield b"audio"

    monkeypatch.setattr(voice_chat_audio, "stream_speech", stream)
    sdk = text_client(monkeypatch, reply)
    first_chunk, second_chunk = b"\x01\x00", b"\x02\x00"
    try:
        async with connect(**voice_env.query, style="mentor", voice="unknown") as ws:
            assert (await ws.receive())["type"] == "websocket.accept"
            await ws.send({"type": "audio_end"})
            assert (await ws.receive_json())["type"] == "no_audio"
            await ws.send({"type": "set_voice", "data": "unknown"})
            for number in range(1, 6):
                await ws.send({"type": "audio_chunk", "data": base64.b64encode(first_chunk).decode()})
                assert (await ws.receive_json())["type"] == "status"
                if number == 1:
                    await ws.send({"type": "set_voice", "data": "client-override"})
                await ws.send({"type": "audio_chunk", "data": base64.b64encode(second_chunk).decode()})
                await ws.send({"type": "audio_end"})
                assert await ws.receive_json() == {"type": "asr_text", "data": "为什么分母会改变？"}
                assert (await ws.receive_json())["type"] == "status"
                assert await ws.receive_json() == {"type": "llm_text", "data": reply}
                assert (await ws.receive_json())["type"] == "subtitle"
                assert base64.b64decode((await ws.receive_json())["data"]) == b"audio"
                assert await ws.receive_json() == {"type": "audio_end"}
    finally:
        await sdk.close()

    assert speech == [(reply, "configured-conversation-voice")] * 5
    first_frames = [call.args[0] for call in socket.send.await_args_list[:4]]
    assert json.loads(first_frames[0])["payload"]["parameters"]["format"] == "pcm"
    assert first_frames[1] == first_chunk
    assert first_frames[2] == second_chunk
    assert json.loads(first_frames[3])["header"]["action"] == "finish-task"
    assert socket.close.await_count == 5
    async with async_session_factory() as db:
        session = await db.scalar(select(VoiceChatSession).where(VoiceChatSession.user_id == voice_env.owner_id))
        assert (session.style, session.status, session.turn_count) == ("mentor", "ended", 5)
        history = list(await db.scalars(select(VoiceChatMessage).where(VoiceChatMessage.session_id == session.id)))
        assert {(item.turn_index, item.role, item.content) for item in history} == {
            (number, role, text)
            for number in range(1, 6)
            for role, text in (("user", "为什么分母会改变？"), ("assistant", reply))
        }


@pytest.mark.parametrize("message", ["not base64!", "AA=="], ids=["invalid-base64", "odd-pcm-length"])
async def test_malformed_audio_never_starts_an_asr_request_or_charges(voice_env, mock_asr_socket, message):
    socket = mock_asr_socket(["未使用"])
    async with connect(**voice_env.query) as ws:
        assert (await ws.receive())["type"] == "websocket.accept"
        await ws.send({"type": "audio_chunk", "data": message})
        result = await ws.receive_json()
        if result["type"] == "status":
            result = await ws.receive_json()
        assert result["type"] == "error"
    socket.send.assert_not_called()
    async with async_session_factory() as db:
        assert not await db.scalar(select(VoiceChatSession).where(VoiceChatSession.user_id == voice_env.owner_id))
        assert not await db.scalar(select(GenerationOperation).where(GenerationOperation.user_id == voice_env.owner_id))


async def test_rejects_when_persistent_session_cannot_start(voice_env, monkeypatch):
    monkeypatch.setattr(voice_chat_ws, "create_voice_chat_session", AsyncMock(return_value=None))
    async with connect(**voice_env.query, voice="client-override") as ws:
        assert (await ws.receive())["type"] == "websocket.accept"
        assert (await ws.receive_json())["type"] == "error"
        close = await ws.receive()
        assert close["type"] == "websocket.close" and close["code"] == 1011
