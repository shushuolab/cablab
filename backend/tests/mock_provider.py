"""通过真实 SDK 的受控 HTTP 响应；不访问供应商。"""

import httpx
from app.services import model_resolver
from app.services.model_transport import GenerationTransport
from openai import AsyncOpenAI


def text_client(monkeypatch, text):
    client = AsyncOpenAI(
        api_key="mock-key",
        base_url="https://mock.invalid/v1",
        max_retries=0,
        http_client=httpx.AsyncClient(
            transport=GenerationTransport(
                inner=httpx.MockTransport(
                    lambda request: httpx.Response(
                        200,
                        json={
                            "id": "controlled-reply",
                            "object": "chat.completion",
                            "created": 1,
                            "model": "mock-model",
                            "choices": [
                                {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}
                            ],
                            "usage": {"prompt_tokens": 100, "completion_tokens": 40, "total_tokens": 140},
                        },
                    )
                )
            )
        ),
    )
    monkeypatch.setattr(model_resolver, "_get_or_create_client", lambda *args: client)
    return client
