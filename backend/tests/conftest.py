"""为每项测试提供独立的测试时钟和受控外部服务。"""

from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic

import pytest
import pytest_asyncio
from app.core import clock

from tests.clock_fixture import get_test_time, set_test_time


@pytest.fixture(autouse=True)
def isolated_clock(monkeypatch):
    # 以单调时钟推进测试时间，保证相邻学习与生成事件保持时间顺序。
    anchor = clock.real_now()
    started = monotonic()

    def test_now() -> datetime:
        return get_test_time() or anchor + timedelta(seconds=monotonic() - started)

    monkeypatch.setattr(clock, "real_now", test_now)
    yield
    set_test_time(None)


@pytest.fixture(autouse=True)
def no_live_paid_http(monkeypatch):
    """付费接口一律使用 HTTP/SDK 模拟；回归不能意外消费真实模型或语音费用。"""
    from urllib.parse import urlsplit

    import httpx
    import websockets

    original = httpx.AsyncHTTPTransport.handle_async_request

    async def guarded(transport, request):
        paid = request.url.path.endswith(
            (
                "/chat/completions",
                "/embeddings",
                "/images/generations",
                "/audio/speech",
                "/audio/transcriptions",
                "/SpeechSynthesizer",
            )
        )
        if paid and request.url.host not in {"127.0.0.1", "localhost", "::1"}:
            raise AssertionError("付费模型接口必须使用 MockTransport 或受控本地模拟服务")
        return await original(transport, request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", guarded)
    connect = websockets.connect

    def guarded_speech(uri, *args, **kwargs):
        if urlsplit(uri).hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise AssertionError("付费语音连接必须使用受控模拟服务")
        return connect(uri, *args, **kwargs)

    monkeypatch.setattr(websockets, "connect", guarded_speech)


def pytest_collection_modifyitems(items):
    """只为异步测试安装连接池边界；纯同步模型/算法测试不访问数据库。"""
    import inspect

    tests_dir = Path(__file__).resolve().parent
    for item in items:
        if item.path.is_relative_to(tests_dir) and inspect.iscoroutinefunction(getattr(item, "obj", None)):
            item.fixturenames.insert(0, "database_pool_guard")
            if item.path.name in {"test_plans.py", "test_sessions.py", "test_stats.py", "test_review_session.py"}:
                item.fixturenames.insert(1, "study_provider")
            if item.path.name in {
                "test_card_chat_api.py",
                "test_chat_attachments.py",
                "test_content_controls.py",
                "test_guided_outline_generation.py",
                "test_guided_outline_api.py",
                "test_guided_files_api.py",
                "test_guided_learning_mode.py",
                "test_guided_outline_agent_tools.py",
                "test_guided_outline_commit.py",
                "test_guided_outline_agent.py",
                "test_chapter_kp_agent.py",
                "test_outline_edit_api.py",
                "test_outline_edit_chat_api.py",
                "test_reserved_lesson_pipeline.py",
                "test_knowledge_card.py",
                "test_daily_pacing_api.py",
                "test_lesson_reservations.py",
                "test_lesson_multi_kp.py",
                "test_lesson_scheduler.py",
                "test_lesson_stop.py",
            }:
                item.fixturenames.insert(1, "service_models")


@pytest_asyncio.fixture
async def database_pool_guard():
    from app.core.database import engine

    await engine.dispose()
    yield
    await engine.dispose()


@pytest.fixture
def service_models(monkeypatch):
    """业务测试只解析实例配置；各场景控制 SDK 响应。"""
    from app.core.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "ai_base_url", "https://mock.invalid/v1")
    monkeypatch.setattr(settings, "ai_api_key", "test-key")
    monkeypatch.setattr(settings, "ai_text_model", "mock-model")
    monkeypatch.setattr(settings, "ai_embedding_model", "mock-vector")
    monkeypatch.setattr(settings, "ai_image_model", "mock-image")


@pytest_asyncio.fixture
async def study_provider(monkeypatch, service_models):
    """计划/会话/历史集成回归走真实 SDK 与数据库，响应由本地 HTTP transport 控制。"""
    import json

    import httpx
    from app.core.clock import today
    from app.services import model_resolver
    from app.services.model_transport import GenerationTransport
    from openai import AsyncOpenAI

    counter = 0

    async def provider(request):
        nonlocal counter
        counter += 1
        payload = json.loads(request.content)
        if request.url.path.endswith("/embeddings"):
            vector = [0.0] * 2048
            vector[counter % 2048] = 1.0
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "model": payload["model"],
                    "data": [{"object": "embedding", "index": 0, "embedding": vector}],
                    "usage": {"prompt_tokens": 8, "total_tokens": 8},
                },
            )
        name = payload.get("response_format", {}).get("json_schema", {}).get("name")
        if not name and payload.get("response_format", {}).get("type") == "json_object":
            prompt = payload["messages"][0]["content"]
            if "estimated_completion_date" in prompt:
                name = "PlanGenerationResponse"
            elif '"overall"' in prompt:
                name = "SessionSummaryAIResponse"
            elif "question_requirements" in prompt:
                name = "KpSnapshotMergeAIResponse"

        result = {
            "PlanGenerationResponse": {
                "estimated_cycle_days": 30,
                "estimated_completion_date": today().isoformat(),
                "total_daily_questions": 3,
                "explanation": "每天完成少量练习。",
            },
            "SessionSummaryAIResponse": {
                "overall": "已完成本次练习。",
                "highlight": "积累了新的学习记录。",
                "suggestion": "明天继续复习。",
            },
            "KpSnapshotMergeAIResponse": {"snapshot": "已经练习概念区分。", "question_requirements": []},
            "QuestionTypePlan": {"suitable_types": ["choice_single"]},
        }.get(
            name,
            {
                "type": "choice_single",
                "content": {
                    "stem": f"第 {counter} 次练习：理解概念时，哪种方法更可靠？",
                    "options": [{"label": "A", "text": "结合条件辨析实际含义"}, {"label": "B", "text": "只凭字面猜测"}],
                },
                "standard_answer": "A",
                "explanation": "结合适用条件和具体案例可以准确区分概念。",
            },
        )
        return httpx.Response(
            200,
            json={
                "id": f"study-{counter}",
                "object": "chat.completion",
                "created": 1,
                "model": payload["model"],
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": json.dumps(result, ensure_ascii=False)},
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
            },
        )

    client = AsyncOpenAI(
        api_key="mock-key",
        base_url="https://mock.invalid/v1",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=GenerationTransport(inner=httpx.MockTransport(provider))),
    )
    monkeypatch.setattr(model_resolver, "_get_or_create_client", lambda *args: client)
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "question_dialogue_ratio", 0)
    monkeypatch.setattr(get_settings(), "user_profile_injection_enabled", False)
    yield
    await client.close()
