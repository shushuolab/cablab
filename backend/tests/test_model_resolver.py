"""文本功能共用实例 LLM，专用模型独立解析。"""

from uuid import uuid4

import pytest
from app.core.config import get_settings
from app.core.generation_context import use_generation_operation
from app.services.model_resolver import FunctionPointNotConfiguredError, resolve_ai_call


@pytest.mark.asyncio
async def test_model_selection_with_and_without_generation_context(service_models, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "user_profile_injection_enabled", False)
    uid = uuid4()
    for user_id in (None, uid):
        for point in ("outline_skeleton", "goal_validation", "question_generation", "debate_judge", "voice_chat"):
            call = await resolve_ai_call(None, user_id, point, 0.23)
            assert call.model == "mock-model" and call.temperature == 0.23
    with use_generation_operation(user_id=uid, operation_id=uuid4()):
        call = await resolve_ai_call(None, uid, "outline_skeleton", 0)
        assert call.model == "mock-model"
        assert (await resolve_ai_call(None, uid, "text_embedding", 0)).model == "mock-vector"
        assert (await resolve_ai_call(None, uid, "draw_lesson_image", 0)).model == "mock-image"


@pytest.mark.asyncio
async def test_missing_llm_does_not_change_embedding(service_models, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "ai_text_model", "")
    with pytest.raises(FunctionPointNotConfiguredError):
        await resolve_ai_call(None, None, "goal_validation", 0)
    monkeypatch.setattr(settings, "ai_embedding_base_url", "https://vector.invalid/v1")
    vector = await resolve_ai_call(None, None, "text_embedding", 0)
    assert str(vector.client.base_url) == "https://vector.invalid/v1/"
    assert vector.model == "mock-vector"
    assert vector.client.api_key != settings.ai_api_key


@pytest.mark.asyncio
async def test_accepted_task_owner_is_preserved_without_explicit_user(service_models, monkeypatch):
    from app.core.generation_context import REQUIRES_OPERATION_HEADER
    from app.services.ai_tracing import trace_scope

    monkeypatch.setattr(get_settings(), "user_profile_injection_enabled", False)
    owner = uuid4()
    with trace_scope(None), use_generation_operation(user_id=owner, operation_id=uuid4()):
        call = await resolve_ai_call(None, None, "question_generation", 0)
        assert call.client.default_headers[REQUIRES_OPERATION_HEADER] == str(owner)


@pytest.mark.asyncio
async def test_retried_generation_preserves_owner_without_call_budget():
    from app.core.database import async_session_factory, engine
    from app.core.generation_context import InactiveGenerationError, assert_active_call
    from app.models.user import User
    from app.services.generation_jobs import generation_jobs

    uid = uuid4()
    async with async_session_factory.begin() as db:
        db.add(User(id=uid, username=uid.hex, nickname="测试", password_hash="disabled"))
    try:
        async with async_session_factory() as db:
            first = await generation_jobs.reserve(db, uid, "question", "same-key")
            duplicate = await generation_jobs.reserve(db, uid, "question", "same-key")
            assert duplicate.id == first.id
            await db.commit()
            with use_generation_operation(user_id=uid, operation_id=first.id):
                with pytest.raises(InactiveGenerationError):
                    await assert_active_call(str(uuid4()))
                for _ in range(513):
                    assert await assert_active_call(str(uid)) is None
                await db.refresh(first)
                assert first.provider_calls == 513
            await generation_jobs.release(db, uid, first.id)
            await db.commit()
            with use_generation_operation(user_id=uid, operation_id=first.id), pytest.raises(InactiveGenerationError):
                await assert_active_call(str(uid))
            async with generation_jobs.run(db, uid, "question", "same-key") as retry:
                assert retry.id != first.id
                assert await assert_active_call(str(uid)) is None
    finally:
        async with async_session_factory.begin() as db:
            await db.delete(await db.get(User, uid))
        await engine.dispose()
