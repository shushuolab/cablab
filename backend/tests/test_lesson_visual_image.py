"""正式课堂图片下载与模型调用协议。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from app.services import ai_call, lesson_visual_image
from app.services.ai_call import AIResponseError
from openai import AsyncOpenAI


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "http://test.aliyuncs.com/a.png",
        "https://127.0.0.1/a.png",
        "https://test.aliyuncs.com.evil.example/a.png",
        "file:///tmp/x.png",
    ],
)
async def test_image_download_rejects_untrusted_origins(url):
    with pytest.raises(AIResponseError, match="下载地址"):
        await lesson_visual_image.download_generated_image(url)


@pytest.mark.asyncio
@pytest.mark.parametrize("references", [None, ["data:image/png;base64,Zmlyc3Q="]])
@pytest.mark.parametrize("model_name", ["qwen-image-3.0", "qwen-image-2.1-turbo", "configured-image-model"])
@pytest.mark.parametrize("extra_body", [{}, {"prompt_extend_mode": "direct", "watermark": False}])
async def test_image_wrapper_uses_generations_extension_and_disables_retries(
    monkeypatch, references, model_name, extra_body
):
    requests = []

    async def handler(request):
        import json

        assert request.extensions["timeout"]["read"] == 600
        requests.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"created": 1, "data": [{"url": "https://test.aliyuncs.com/a.png"}]})

    async with AsyncOpenAI(
        api_key="not-a-real-key",
        base_url="https://test.example/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    ) as client:
        resolved = SimpleNamespace(
            client=client,
            model=model_name,
            enable_thinking=False,
            extra_body=extra_body,
        )
        monkeypatch.setattr("app.services.model_resolver.resolve_ai_call", AsyncMock(return_value=resolved))
        result = await ai_call.resolve_and_call_ai_image(None, uuid4(), "黑白简笔画", references, "640x448")
    assert result["model"] == model_name
    path, body = requests[0]
    assert path == "/v1/images/generations"
    assert body["size"] == "640x448" and body["n"] == 1
    if extra_body:
        assert body["prompt_extend_mode"] == "direct"
        assert body["watermark"] is False
    else:
        assert "prompt_extend_mode" not in body
        assert "watermark" not in body
    assert "enable_thinking" not in body
    if references:
        assert body["image"] == references
    else:
        assert "image" not in body
