"""业务层语音合成入口，统一使用百炼流式 MP3。"""

from app.services.tts_client import bailian_tts_stream


async def stream_speech(text: str, voice_type: str, **kwargs):
    async for chunk in bailian_tts_stream(text, voice_type, **kwargs):
        yield chunk
