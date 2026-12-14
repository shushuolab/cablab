"""隔离 PostgreSQL schema：事务采集、租约、增量提交和生命周期。"""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio
from app.core.clock import now
from app.core.config import get_settings
from app.models.base import Base
from app.models.guided_outline import GuidedOutlineDraft, GuidedOutlineMessage
from app.models.user import User
from app.models.user_profile import UserProfile
from app.models.user_profile import UserProfileMaterial as Material
from app.models.user_profile import UserProfileRevision as Revision
from app.services import user_profile as service
from app.services.user_profile_capture import enqueue
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool


@pytest_asyncio.fixture
async def store(monkeypatch):
    settings = get_settings()
    schema = "profile_test_" + uuid4().hex
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    isolated = engine.execution_options(schema_translate_map={None: schema})
    factory = async_sessionmaker(isolated, expire_on_commit=False)
    monkeypatch.setattr(service, "async_session_factory", factory)
    monkeypatch.setattr(settings, "user_profile_capture_enabled", False)
    monkeypatch.setattr(settings, "user_profile_injection_enabled", True)
    monkeypatch.setattr(settings, "user_profile_generation_enabled", True)
    uid = uuid4()
    try:
        async with isolated.begin() as conn:
            await conn.run_sync(
                lambda sync: Base.metadata.create_all(
                    sync, tables=[table for table in Base.metadata.sorted_tables if table.name != "refresh_tokens"]
                )
            )
        async with factory() as db:
            db.add(User(password_hash="disabled-test-account", id=uid, username="profile_test", nickname="测试"))
            await db.commit()
        yield factory, uid, settings
    finally:
        async with engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await engine.dispose()


async def add_material(factory, uid, content="以后请先举例", key=None):
    async with factory() as db:
        await db.execute(enqueue(uid, "card_chat", "thread", key or str(uuid4()), content, "this kp"))
        await db.commit()


def mock_model(monkeypatch, generator):
    monkeypatch.setattr(service, "resolve_ai_call", AsyncMock(return_value=SimpleNamespace(model="fake")))
    monkeypatch.setattr(service, "_generate", generator)


@pytest.mark.asyncio
async def test_new_messages_only_atomic_rollback_and_source_deletion(store, monkeypatch):
    factory, uid, settings = store
    draft_id = uuid4()
    async with factory() as db:
        db.add(GuidedOutlineDraft(id=draft_id, user_id=uid))
        await db.flush()
        db.add(GuidedOutlineMessage(draft_id=draft_id, role="user", content="历史表达", seq=1))
        await db.commit()
    monkeypatch.setattr(settings, "user_profile_capture_enabled", True)
    async with factory() as db:
        db.add(GuidedOutlineMessage(draft_id=draft_id, role="user", content="回滚表达", seq=2))
        await db.flush()
        await db.rollback()
    async with factory() as db:
        assert (await db.scalar(select(func.count()).select_from(Material))) == 0
        db.add(GuidedOutlineMessage(draft_id=draft_id, role="user", content="以后先举例", seq=2))
        await db.commit()
        rows = (await db.scalars(select(Material))).all()
        assert len(rows) == 1 and rows[0].content == "以后先举例"
        assert "历史表达" in rows[0].context
        await db.execute(delete(GuidedOutlineMessage).where(GuidedOutlineMessage.draft_id == draft_id))
        await db.execute(delete(GuidedOutlineDraft).where(GuidedOutlineDraft.id == draft_id))
        await db.commit()
        assert await db.scalar(select(func.count()).select_from(Material)) == 1


@pytest.mark.asyncio
async def test_commit_new_arrivals_no_change_and_injection(store, monkeypatch):
    factory, uid, _ = store
    await add_material(factory, uid)

    async def generate(_, payload):
        await add_material(factory, uid, "新的表达")
        return service.ProfileUpdate(
            changed=True,
            profile_text="用户平时喜欢先看案例。",
            evidence_ids=[payload["materials"][0]["id"]],
            reason="明确偏好",
        ), {"total_tokens": 20}

    mock_model(monkeypatch, generate)
    await service.process_user(uid)
    async with factory() as db:
        profile = await db.get(UserProfile, uid)
        assert profile.version == 1 and profile.lease_token is None
        assert "用户平时喜欢先看案例" in await service.build_user_profile_block(db, uid)
        statuses = (await db.scalars(select(Material.status).order_by(Material.created_at))).all()
        assert statuses == ["processed", "pending"]

    async def unchanged(_, payload):
        return service.ProfileUpdate(
            changed=False, profile_text=payload["old_profile"], evidence_ids=[], reason="无变化"
        ), {}

    mock_model(monkeypatch, unchanged)
    await service.process_user(uid)
    async with factory() as db:
        assert (await db.get(UserProfile, uid)).version == 1
        assert await db.scalar(select(func.count()).select_from(Revision)) == 2


@pytest.mark.asyncio
async def test_lease_expiry_failure_retries_and_manual_recovery(store, monkeypatch):
    factory, uid, _ = store
    await add_material(factory, uid)
    assert await service._claim(uid)
    assert await service._claim(uid) is None
    async with factory() as db:
        await db.execute(
            update(UserProfile).where(UserProfile.user_id == uid).values(lease_until=now() - timedelta(seconds=1))
        )
        await db.commit()
    monkeypatch.setattr(service, "resolve_ai_call", AsyncMock(side_effect=RuntimeError("fake")))
    for attempt in range(1, 4):
        await service.process_user(uid)
        async with factory() as db:
            profile = await db.get(UserProfile, uid)
            assert profile.attempts == attempt and profile.text == ""
            assert await db.scalar(select(Material.status)) == "pending"
            profile.retry_at = now() - timedelta(seconds=1)
            await db.commit()
    async with factory() as db:
        assert (await db.get(UserProfile, uid)).status == "failed"
        await service.retry_failed_user(db, uid)
        await db.commit()
        assert (await db.get(UserProfile, uid)).status == "pending"


@pytest.mark.asyncio
async def test_user_deletion_during_model_call_cannot_recreate(store, monkeypatch):
    factory, uid, _ = store
    await add_material(factory, uid)

    async def generate(_, payload):
        async with factory() as db:
            await db.execute(delete(User).where(User.id == uid))
            await db.commit()
        return service.ProfileUpdate(
            changed=True, profile_text="偏好案例", evidence_ids=[payload["materials"][0]["id"]], reason="测试"
        ), {}

    mock_model(monkeypatch, generate)
    await service.process_user(uid)
    async with factory() as db:
        for cls in (UserProfile, Material, Revision):
            assert await db.scalar(select(func.count()).select_from(cls)) == 0


@pytest.mark.asyncio
async def test_chunks_dedupe_and_retention(store, monkeypatch):
    factory, uid, settings = store
    monkeypatch.setattr(settings, "user_profile_material_chars", 100)
    await add_material(factory, uid, "长" * 150, "same")
    await add_material(factory, uid, "长" * 150, "same")

    async def unchanged(_, payload):
        return service.ProfileUpdate(changed=False, profile_text="", evidence_ids=[], reason="无个人信息"), {}

    mock_model(monkeypatch, unchanged)
    await service.process_user(uid)
    async with factory() as db:
        material = (await db.scalars(select(Material))).one()
        assert material.offset == 100 and material.status == "pending"
    await service.process_user(uid)
    async with factory() as db:
        material = (await db.scalars(select(Material))).one()
        assert material.offset == 150 and material.status == "processed"
        material.processed_at = now() - timedelta(days=8)
        await db.commit()
    monkeypatch.setattr(settings, "user_profile_generation_enabled", False)
    await service.tick()
    async with factory() as db:
        assert (await db.scalars(select(Material))).one().content is None


@pytest.mark.asyncio
async def test_capture_all_expression_sources_and_json_ids(store, monkeypatch):
    from app.models.dispute import Dispute
    from app.models.knowledge_card import CardChatConversation, CardChatMessage
    from app.models.knowledge_point import KnowledgePoint
    from app.models.lesson_reservation import LessonReservation
    from app.models.outline import Outline
    from app.models.outline_edit import OutlineEdit
    from app.models.question import Question
    from app.models.response import Response
    from app.models.session import Session
    from app.models.voice_chat import VoiceChatMessage, VoiceChatSession

    factory, uid, settings = store
    async with factory() as db:
        outline = Outline(id=uuid4(), user_id=uid, domain="Python")
        db.add(outline)
        await db.flush()
        kp = KnowledgePoint(
            id=uuid4(), outline_id=outline.id, title="变量", description="说明", chapter_index=0, order_index=0
        )
        db.add(kp)
        await db.flush()
        question = Question(id=uuid4(), outline_id=outline.id, kp_id=kp.id, content_json={}, standard_answer="A")
        session = Session(id=uuid4(), user_id=uid, type="daily", kp_queue=[])
        conv = CardChatConversation(id=uuid4(), user_id=uid, kp_id=kp.id)
        voice = VoiceChatSession(id=uuid4(), user_id=uid, outline_id=outline.id, kp_id=kp.id)
        draft = GuidedOutlineDraft(id=uuid4(), user_id=uid)
        db.add_all([question, session, conv, voice, draft])
        await db.commit()
        monkeypatch.setattr(settings, "user_profile_capture_enabled", True)
        response = Response(
            id=uuid4(), question_id=question.id, session_id=session.id, user_answer="A", engagement_seconds=20
        )
        db.add(response)
        await db.flush()
        dispute = Dispute(
            id=uuid4(), response_id=response.id, dialogue_json=[{"role": "user", "content": "这题换个例子"}]
        )
        edit = OutlineEdit(id=uuid4(), outline_id=outline.id, messages=[{"role": "user", "content": "我做财务工作"}])
        db.add_all(
            [
                dispute,
                edit,
                CardChatMessage(conversation_id=conv.id, seq=1, role="user", content="以后先举例"),
                VoiceChatMessage(session_id=voice.id, turn_index=1, role="user", content="我是Python初学者"),
                LessonReservation(
                    user_id=uid,
                    outline_id=outline.id,
                    kp_id=kp.id,
                    scheduled_at=now(),
                    start_generation_at=now(),
                    requirements="本节课少讲公式",
                ),
            ]
        )
        draft.preferences_json = {"style_note": "通常先讲案例"}
        kp.user_note = "这个知识点多讲一些"
        await db.commit()
        assert dispute.dialogue_json[0]["id"]
        assert edit.messages[0]["id"]
        materials = (await db.scalars(select(Material))).all()
        assert {m.source for m in materials} >= {
            "dispute",
            "outline_edit",
            "card_chat",
            "voice_chat",
            "lesson_requirement",
            "goal_preferences",
            "kp_note",
            "behavior",
        }
        # 同一对象无实质变化时再次flush，不重新登记历史消息。
        count = len(materials)
        dispute.summary_status = "ready"
        await db.commit()
        assert await db.scalar(select(func.count()).select_from(Material)) == count


@pytest.mark.asyncio
async def test_daily_behavior_threshold_and_no_duplicate_stats(store):
    import json

    factory, uid, _ = store
    async with factory() as db:
        for day in range(1, 6):
            payload = json.dumps(
                {"kind": "answer", "date": (now() - timedelta(days=day)).date().isoformat(), "hour": 20, "seconds": 30}
            )
            await db.execute(enqueue(uid, "behavior", "activity", str(day), payload, "objective", behavior=True))
        await db.commit()
    await service._aggregate_behavior()
    await service._aggregate_behavior()
    async with factory() as db:
        rows = (await db.scalars(select(Material).where(Material.source == "behavior_trend"))).all()
        assert len(rows) == 1 and json.loads(rows[0].content)["active_days"] == 5


@pytest.mark.asyncio
async def test_independent_users_can_claim_without_global_capacity_limit(store):
    factory, uid, _ = store
    other, third = uuid4(), uuid4()
    async with factory() as db:
        db.add_all(
            [
                User(password_hash="disabled-test-account", id=other, username="other", nickname="测试"),
                User(password_hash="disabled-test-account", id=third, username="third", nickname="测试"),
            ]
        )
        await db.commit()
    assert await service._claim(uid)
    assert await service._claim(other)
    assert await service._claim(third)
    assert await service._claim(uid) is None


@pytest.mark.asyncio
async def test_expiry_without_new_dialogue_and_disabled_injection(store, monkeypatch):
    factory, uid, settings = store
    async with factory() as db:
        db.add(
            UserProfile(
                user_id=uid,
                text="用户偏好案例。2025-01-01确认：近期每天只能学习十分钟。",
                last_reviewed_at=now() - timedelta(days=31),
            )
        )
        await db.commit()
    await service.tick()
    async with factory() as db:
        assert await db.scalar(select(func.count()).select_from(Material).where(Material.source == "expiry_check")) == 1
        monkeypatch.setattr(settings, "user_profile_injection_enabled", False)
        assert await service.build_user_profile_block(db, uid) == ""


@pytest.mark.asyncio
async def test_injection_allowlist_resolves_without_model_requests(store, service_models):
    from app.services.model_resolver import resolve_ai_call

    factory, uid, _ = store
    excluded = {"goal_validation", "file_digest", "kp_snapshot_update", "choice_explanation"}
    async with factory() as db:
        db.add(UserProfile(user_id=uid, text="用户偏好案例。"))
        await db.commit()
        for key in service.PROFILE_FUNCTIONS | excluded:
            resolved = await resolve_ai_call(db, uid, key, temperature=0.2)
            assert bool(resolved.user_profile_block) == (key in service.PROFILE_FUNCTIONS and key != "voice_chat")
