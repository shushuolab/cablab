"""百炼语音连接配置和任务协议，不向日志输出密钥或供应商响应正文。"""

import asyncio
import contextlib
import json
from urllib.parse import urlsplit, urlunsplit

from app.core.config import get_settings


def is_bailian_host(host: str) -> bool:
    return host in {
        "dashscope.aliyuncs.com",
        "dashscope-intl.aliyuncs.com",
        "dashscope-us.aliyuncs.com",
    } or host.endswith(".maas.aliyuncs.com")


def speech_api_key() -> str:
    settings = get_settings()
    if settings.voice_model_api_key.strip():
        return settings.voice_model_api_key.strip()
    destination = urlsplit(settings.voice_model_base_url).hostname
    if destination and not is_bailian_host(destination):
        return ""
    host = urlsplit(settings.ai_base_url).hostname or ""
    # 文本模型使用其他供应商时，不把该供应商的密钥发往百炼。
    return settings.ai_api_key.strip() if is_bailian_host(host) else ""


def speech_voice() -> str:
    """音色仅由实例配置决定，不读取客户端参数或数据库。"""
    return get_settings().voice_default.strip()


def speech_websocket_url() -> str:
    settings = get_settings()
    base = settings.voice_model_base_url.strip()
    if not base:
        host = urlsplit(settings.ai_base_url).hostname or ""
        base = settings.ai_base_url if is_bailian_host(host) else "https://dashscope.aliyuncs.com"
    parsed = urlsplit(base)
    if parsed.scheme not in {"https", "wss", "http", "ws"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("百炼语音地址无效")
    if parsed.scheme in {"http", "ws"} and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("百炼语音连接需要使用加密地址")
    scheme = "wss" if parsed.scheme in {"https", "wss"} else "ws"
    return urlunsplit((scheme, parsed.netloc, "/api-ws/v1/inference", "", ""))


def task_message(action: str, task_id: str, payload: dict) -> str:
    return json.dumps(
        {"header": {"action": action, "task_id": task_id, "streaming": "duplex"}, "payload": payload},
        ensure_ascii=False,
    )


def parse_event(frame: str, task_id: str) -> tuple[str, dict]:
    data = json.loads(frame)
    header = data.get("header") or {}
    if header.get("task_id") not in {None, task_id}:
        raise RuntimeError("百炼语音任务响应不匹配")
    event = header.get("event", "")
    if event == "task-failed":
        # 不透传供应商错误正文，正文可能回显用户输入或连接参数。
        raise RuntimeError("百炼语音服务未能完成请求，请检查模型、音色及授权配置")
    return event, data.get("payload") or {}


async def close_speech_socket(ws, task_id: str, *, cancel: bool) -> None:
    if ws is None:
        return

    async def cleanup() -> None:
        if cancel:
            with contextlib.suppress(Exception):
                async with asyncio.timeout(2):
                    await ws.send(task_message("finish-task", task_id, {"input": {"directive": "cancel"}}))
        with contextlib.suppress(Exception):
            async with asyncio.timeout(5):
                await ws.close()

    pending = asyncio.create_task(cleanup())
    cancelled = False
    while not pending.done():
        try:
            await asyncio.shield(pending)
        except asyncio.CancelledError:
            cancelled = True
    pending.result()
    if cancelled:
        raise asyncio.CancelledError()
