"""Official Zhihu/global search; no scraping, node execution or automatic retries."""

import time
from typing import Literal

import httpx
from pydantic import ValidationError

from app.schemas.zhihu import GlobalSearchRequest, ZhihuSearchRequest, ZhihuSearchResult
from app.services.zhihu_config import load_runtime_config

BASE_URL = "https://developer.zhihu.com/api/v1/content"
ERROR_MESSAGES = {
    10001: "知乎搜索请求参数错误",
    20001: "知乎搜索鉴权失败",
    30001: "知乎搜索请求过于频繁",
    90001: "知乎搜索服务内部错误",
}


class ZhihuAPIError(RuntimeError):
    def __init__(self, message: str, *, code: int | None = None, status_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class ZhihuSearchClient:
    """Inject an HTTP client to reuse its connection pool; its lifetime remains with the caller."""

    def __init__(self, http_client: httpx.AsyncClient | None = None) -> None:
        self._http_client = http_client

    async def zhihu_search(self, query: str, count: int = 10, *, sort_by: str | None = None) -> ZhihuSearchResult:
        request = ZhihuSearchRequest(query=query, count=count, sort_by=sort_by)
        return await self._search("zhihu_search", request.model_dump(by_alias=True, exclude_none=True))

    async def global_search(
        self,
        query: str,
        count: int = 10,
        *,
        filter_expression: str | None = None,
        search_db: Literal["all", "realtime", "static"] = "all",
    ) -> ZhihuSearchResult:
        request = GlobalSearchRequest(
            query=query, count=count, filter_expression=filter_expression, search_db=search_db
        )
        return await self._search("global_search", request.model_dump(by_alias=True, exclude_none=True))

    async def _search(self, endpoint: str, params: dict) -> ZhihuSearchResult:
        config = await load_runtime_config()
        headers = {
            "Authorization": f"Bearer {config.access_secret}",
            "X-Request-Timestamp": str(int(time.time())),
            "Content-Type": "application/json",
        }
        try:
            if self._http_client is None:
                async with httpx.AsyncClient() as client:
                    response = await client.get(
                        f"{BASE_URL}/{endpoint}",
                        params=params,
                        headers=headers,
                        timeout=config.timeout_seconds,
                        follow_redirects=False,
                    )
            else:
                response = await self._http_client.get(
                    f"{BASE_URL}/{endpoint}",
                    params=params,
                    headers=headers,
                    timeout=config.timeout_seconds,
                    follow_redirects=False,
                )
        except httpx.TimeoutException:
            raise ZhihuAPIError("知乎搜索请求超时") from None
        except httpx.RequestError:
            raise ZhihuAPIError("知乎搜索网络请求失败") from None
        if not response.is_success:
            raise ZhihuAPIError("知乎搜索 HTTP 请求失败", status_code=response.status_code)
        # Never echo upstream messages/bodies: an error response could contain credentials.
        try:
            payload = response.json()
        except ValueError:
            raise ZhihuAPIError("知乎搜索响应格式错误") from None
        if not isinstance(payload, dict) or type(payload.get("Code")) is not int:
            raise ZhihuAPIError("知乎搜索响应格式错误")
        code = payload["Code"]
        if code != 0:
            raise ZhihuAPIError(ERROR_MESSAGES.get(code, "知乎搜索调用失败"), code=code)
        try:
            return ZhihuSearchResult.model_validate(payload.get("Data"))
        except ValidationError:
            raise ZhihuAPIError("知乎搜索结果格式错误") from None
