"""Provider parameter compatibility and transparent model requests."""

import json
from uuid import uuid4

import httpx
import pytest
from app.services.model_transport import GenerationTransport
from openai import APIConnectionError, AsyncOpenAI


@pytest.mark.asyncio
async def test_cancelled_generation_is_rechecked_before_sdk_retry(monkeypatch):
    from app.core.generation_context import REQUIRES_OPERATION_HEADER, InactiveGenerationError

    owner = str(uuid4())
    checks, requests = [], []

    async def active(user_id):
        checks.append(user_id)
        if len(checks) > 1:
            raise InactiveGenerationError("本次服务已停止")

    def provider(request):
        requests.append(request)
        assert REQUIRES_OPERATION_HEADER not in request.headers
        return httpx.Response(503, headers={"retry-after": "0.001"}, json={"error": {"message": "retry"}})

    monkeypatch.setattr("app.services.model_transport.assert_active_call", active)
    async with AsyncOpenAI(
        api_key="test-key",
        base_url="https://model.invalid/v1",
        max_retries=1,
        default_headers={REQUIRES_OPERATION_HEADER: owner},
        http_client=httpx.AsyncClient(transport=GenerationTransport(httpx.MockTransport(provider))),
    ) as client:
        with pytest.raises(APIConnectionError) as error:
            await client.chat.completions.create(model="test", messages=[])
    assert isinstance(error.value.__cause__, InactiveGenerationError)
    assert checks == [owner, owner]
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_sse_bytes_are_forwarded_without_preconsumption_and_close_on_interruption():
    state = []
    chunks = [b"data:", ' {"text":"学习"}\n\n'.encode(), b"data: [DONE]\n\n"]

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            for index, chunk in enumerate(chunks):
                state.append(index)
                yield chunk

        async def aclose(self):
            state.append("closed")

    def provider(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Stream())

    async with httpx.AsyncClient(transport=GenerationTransport(httpx.MockTransport(provider))) as client:
        async with client.stream(
            "POST", "https://model.invalid/v1/chat/completions", json={"stream": True}
        ) as response:
            assert state == []
            received = response.aiter_raw()
            assert await anext(received) == chunks[0]
            assert state == [0]
        assert state == [0, "closed"]
        state.clear()
        async with client.stream(
            "POST", "https://model.invalid/v1/chat/completions", json={"stream": True}
        ) as response:
            assert [chunk async for chunk in response.aiter_raw()] == chunks
        assert state == [0, 1, 2, "closed"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    ["https://model.invalid/v1/chat/completions", "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"],
)
async def test_requested_output_is_not_clamped_by_a_shared_budget(url):
    from app.services.model_transport import prepare_generation_request

    request = httpx.Request("POST", url, json={"model": "test", "messages": [], "max_tokens": 32768, "n": 3})
    prepared = await prepare_generation_request(request)
    payload = json.loads(await prepared.aread())
    assert payload["max_tokens"] == 32768
    assert payload["n"] == 3


@pytest.mark.parametrize(
    ("host", "setting", "extensions"),
    [
        ("model.example.org", None, False),
        ("dashscope-intl.aliyuncs.com", None, True),
        ("model.example.org", "on", True),
        ("dashscope.aliyuncs.com", "off", False),
    ],
)
@pytest.mark.asyncio
async def test_model_provider_extensions(host, setting, extensions):
    from app.services.model_transport import DASHSCOPE_PARAMS_HEADER

    def provider(request):
        payload = json.loads(request.content)
        assert ("enable_thinking" in payload) == extensions
        assert ("enable_search" in payload) == extensions
        assert payload["tools"] == []
        assert DASHSCOPE_PARAMS_HEADER not in request.headers
        return httpx.Response(200, json={"choices": []})

    headers = {DASHSCOPE_PARAMS_HEADER: setting} if setting is not None else {}
    async with httpx.AsyncClient(transport=GenerationTransport(httpx.MockTransport(provider))) as client:
        await client.post(
            f"https://{host}/v1/chat/completions",
            headers=headers,
            json={"model": "test", "tools": [], "enable_thinking": False, "enable_search": True},
        )
