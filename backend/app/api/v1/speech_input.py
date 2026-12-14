"""公共输入框语音转文字端点。"""

import contextlib
import logging
from uuid import uuid4

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.api.deps import get_current_user_ws
from app.api.v1.voice_chat_ws import VoiceTurnSkippedError
from app.core.database import async_session_factory
from app.services.asr_client import AsrClient
from app.services.bailian_speech import speech_api_key
from app.services.generation_jobs import generation_jobs
from app.services.speech_input import transcribe_input

router = APIRouter()
logger = logging.getLogger(__name__)


@router.websocket("/ws/speech-input")
async def speech_input_ws(websocket: WebSocket) -> None:
    await websocket.accept()
    async with async_session_factory() as db:
        user = await get_current_user_ws(websocket, db)
    if user is None:
        await websocket.close(code=4001, reason="Unauthorized")
        return
    if not speech_api_key():
        await websocket.send_json({"type": "error", "message": "语音输入暂不可用，请使用文字输入"})
        await websocket.close()
        return
    try:
        async with (
            async_session_factory() as db,
            generation_jobs.run(db, user.id, "speech_input", f"speech-input:{uuid4()}") as operation,
        ):

            async def delivered(text):
                if not text:
                    raise VoiceTurnSkippedError()
                await generation_jobs.finalize(db, user.id, operation.id)
                await db.commit()

            async def before_audio():
                from app.core.generation_context import assert_active_call

                await assert_active_call(str(user.id))

            done = await transcribe_input(
                websocket,
                AsrClient(),
                on_result=delivered,
                on_audio=before_audio,
            )
            if not done:
                raise VoiceTurnSkippedError()
    except VoiceTurnSkippedError:
        pass
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.warning("语音输入转写失败: %s", type(exc).__name__)
        message = str(exc) if isinstance(exc, ValueError) else "语音识别失败，请重试"
        with contextlib.suppress(Exception):
            await websocket.send_json({"type": "error", "message": message})
    finally:
        with contextlib.suppress(Exception):
            await websocket.close()
