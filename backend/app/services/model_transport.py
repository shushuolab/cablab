"""模型调用前校验生成任务，并适配供应商扩展参数；响应原样透传。"""

import json

import httpx

from app.core.generation_context import REQUIRES_OPERATION_HEADER, assert_active_call

DASHSCOPE_PARAMS_HEADER = "x-cablab-dashscope-params"


async def prepare_generation_request(request: httpx.Request) -> httpx.Request:
    extension_setting = request.headers.pop(DASHSCOPE_PARAMS_HEADER, None)
    if not request.url.path.endswith("/chat/completions"):
        return request
    host = request.url.host.lower()
    dashscope = (
        extension_setting == "on"
        if extension_setting is not None
        else host.endswith(".aliyuncs.com") and any(part.startswith("dashscope") for part in host.split("."))
    )
    if dashscope:
        return request
    payload = json.loads(await request.aread())
    for key in ("enable_thinking", "thinking_budget", "enable_search", "search_options"):
        payload.pop(key, None)
    headers = request.headers.copy()
    headers.pop("content-length", None)
    return httpx.Request(request.method, request.url, headers=headers, json=payload, extensions=request.extensions)


class GenerationTransport(httpx.AsyncBaseTransport):
    def __init__(self, inner: httpx.AsyncBaseTransport | None = None) -> None:
        self.inner = inner or httpx.AsyncHTTPTransport(retries=0)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        required = request.headers.pop(REQUIRES_OPERATION_HEADER, None)
        if required:
            await assert_active_call(required)
        return await self.inner.handle_async_request(await prepare_generation_request(request))

    async def aclose(self) -> None:
        await self.inner.aclose()
