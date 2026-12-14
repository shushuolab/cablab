"""Bailian protocol fixtures; all speech tests stay offline."""

import json
from unittest.mock import AsyncMock


def event(name, *, output=None, usage=None):
    payload = {}
    if output is not None:
        payload["output"] = output
    if usage is not None:
        payload["usage"] = usage
    return json.dumps({"header": {"event": name}, "payload": payload})


def socket(monkeypatch, module, frames):
    class Socket:
        def __init__(self):
            self.send = AsyncMock()
            self.close = AsyncMock()

        async def recv(self):
            return event("task-started")

        async def __aiter__(self):
            for frame in frames:
                if isinstance(frame, BaseException):
                    raise frame
                yield frame

    connection = Socket()
    monkeypatch.setattr(module.websockets, "connect", AsyncMock(return_value=connection))
    monkeypatch.setattr(module, "speech_api_key", lambda: "test-key")
    return connection
