"""Validate the official wire contract without credentials, network calls or paid retries."""

import time
from unittest.mock import AsyncMock

import httpx
import pytest
from app.schemas.zhihu import GlobalSearchRequest, ZhihuSearchRequest
from app.services import zhihu_client
from app.services.zhihu_config import ZhihuNotConfiguredError, ZhihuRuntimeConfig
from pydantic import ValidationError

SECRET = "test-secret-never-log-this"


@pytest.fixture
def config(monkeypatch):
    load = AsyncMock(return_value=ZhihuRuntimeConfig(SECRET, 17))
    monkeypatch.setattr(zhihu_client, "load_runtime_config", load)
    return load


def success():
    return {
        "Code": 0,
        "Data": {
            "HasMore": False,
            "SearchHashId": "search-1",
            "Items": [
                {
                    "Title": "泛型教程",
                    "ContentType": "Article",
                    "ContentID": "article-1",
                    "ContentText": "理解 <em>Java</em> 泛型",
                    "Url": "https://example.com/a?utm_source=zhihu",
                    "CommentCount": 12,
                    "VoteUpCount": 30,
                    "CreateTime": 1745486539,
                    "RankingScore": 0.95,
                    "CommentInfoList": [{"Content": "示例清楚"}],
                }
            ],
        },
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["zhihu_search", "global_search"])
async def test_search_contract_and_normalized_results(config, kind):
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json=success())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        client = zhihu_client.ZhihuSearchClient(http)
        if kind == "zhihu_search":
            result = await client.zhihu_search(" Java 泛型 & 边界 ", 8, sort_by="VoteUpCount:desc:(10,100)")
        else:
            result = await client.global_search(
                " Java 泛型 & 边界 ",
                20,
                filter_expression='host=="docs.oracle.com" AND publish_time>=1745486539',
                search_db="static",
            )
    request = requests[0]
    assert request.method == "GET"
    assert str(request.url).startswith(f"{zhihu_client.BASE_URL}/{kind}?")
    assert request.url.params["Query"] == "Java 泛型 & 边界"
    assert request.headers["Authorization"] == f"Bearer {SECRET}"
    assert abs(int(request.headers["X-Request-Timestamp"]) - time.time()) < 5
    assert request.headers["Content-Type"] == "application/json"
    assert request.extensions["timeout"]["read"] == 17
    if kind == "zhihu_search":
        assert dict(request.url.params) == {
            "Query": "Java 泛型 & 边界",
            "Count": "8",
            "SortBy": "VoteUpCount:desc:(10,100)",
        }
    else:
        assert request.url.params["Count"] == "20"
        assert request.url.params["Filter"] == 'host=="docs.oracle.com" AND publish_time>=1745486539'
        assert request.url.params["SearchDB"] == "static"
    assert result.search_hash_id == "search-1"
    item = result.items[0]
    assert item.title == "泛型教程" and item.vote_up_count == 30
    assert item.content_text == "理解 <em>Java</em> 泛型"
    assert item.url == "https://example.com/a?utm_source=zhihu"
    assert item.comment_info_list[0].content == "示例清楚"
    assert item.ranking_score == 0.95
    assert item.author_name is None


@pytest.mark.asyncio
async def test_empty_results_and_optional_metadata(config):
    body = {"Code": 0, "Data": {"HasMore": False, "Items": [], "EmptyReason": "暂无匹配内容"}}
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body))) as http:
        result = await zhihu_client.ZhihuSearchClient(http).zhihu_search("Java")
    assert result.items == [] and result.empty_reason == "暂无匹配内容"


@pytest.mark.asyncio
async def test_default_transport_is_closed(config, monkeypatch):
    http = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=success())))
    monkeypatch.setattr(zhihu_client.httpx, "AsyncClient", lambda: http)
    await zhihu_client.ZhihuSearchClient().global_search("Java")
    assert http.is_closed


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [302, 401, 429, 500])
async def test_http_errors_do_not_follow_redirects_or_retry_or_expose_body(config, status):
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(status, headers={"Location": "https://other.example/"}, text=SECRET)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle), follow_redirects=True) as http:
        with pytest.raises(zhihu_client.ZhihuAPIError) as error:
            await zhihu_client.ZhihuSearchClient(http).global_search("Java")
    assert len(requests) == 1
    assert error.value.status_code == status and SECRET not in str(error.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [10001, 20001, 30001, 90001, 12345])
async def test_business_errors_are_typed_and_redacted(config, code):
    body = {"Code": code, "Message": SECRET}
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body))) as http:
        with pytest.raises(zhihu_client.ZhihuAPIError) as error:
            await zhihu_client.ZhihuSearchClient(http).zhihu_search("Java")
    assert error.value.code == code and SECRET not in str(error.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [[], {}, {"Code": False}, {"Code": 0}, {"Code": 0, "Data": {"HasMore": False}}])
async def test_malformed_envelopes_and_results(config, body):
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body))) as http:
        with pytest.raises(zhihu_client.ZhihuAPIError):
            await zhihu_client.ZhihuSearchClient(http).global_search("Java")


@pytest.mark.asyncio
async def test_non_json_body_is_redacted(config):
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, text=SECRET))) as http:
        with pytest.raises(zhihu_client.ZhihuAPIError) as error:
            await zhihu_client.ZhihuSearchClient(http).global_search("Java")
    assert SECRET not in str(error.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", [httpx.ReadTimeout, httpx.ConnectError])
async def test_transport_errors_are_redacted_and_not_retried(config, error_type):
    requests = []

    def handle(request):
        requests.append(request)
        raise error_type(SECRET, request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        with pytest.raises(zhihu_client.ZhihuAPIError) as error:
            await zhihu_client.ZhihuSearchClient(http).zhihu_search("Java")
    assert len(requests) == 1 and SECRET not in str(error.value)


@pytest.mark.asyncio
async def test_missing_config_never_sends_request(config):
    config.side_effect = ZhihuNotConfiguredError("未配置")

    def unexpected_request(_):
        pytest.fail("Unconfigured search must not send an HTTP request")

    async with httpx.AsyncClient(transport=httpx.MockTransport(unexpected_request)) as http:
        with pytest.raises(ZhihuNotConfiguredError):
            await zhihu_client.ZhihuSearchClient(http).global_search("Java")


@pytest.mark.parametrize(
    "request_type,kwargs",
    [
        (ZhihuSearchRequest, {"query": "  "}),
        (ZhihuSearchRequest, {"query": "Java", "count": 11}),
        (GlobalSearchRequest, {"query": "Java", "count": 21}),
        (GlobalSearchRequest, {"query": "Java", "count": 0}),
        (GlobalSearchRequest, {"query": "Java", "search_db": "unknown"}),
    ],
)
def test_invalid_parameters_fail_before_network(request_type, kwargs):
    with pytest.raises(ValidationError):
        request_type(**kwargs)
