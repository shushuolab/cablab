"""Deleting a target must preserve historical content and account ownership."""

from datetime import timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
from app.api.deps import get_current_user
from app.core.clock import now, today
from app.core.database import engine, get_db
from app.main import app
from app.models.dispute import Dispute
from app.models.easy_lesson import EasyLesson
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.question import Question
from app.models.response import Response
from app.models.session import Session
from app.models.user import User
from app.services import outline_service
from app.services.account_service import delete_account
from app.services.storage import LocalStorageBackend
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


@pytest_asyncio.fixture(autouse=True)
async def dispose_pool():
    yield
    await engine.dispose()


@pytest_asyncio.fixture
async def scenario(tmp_path, monkeypatch):
    storage = LocalStorageBackend(str(tmp_path))
    monkeypatch.setattr("app.services.storage.get_storage_backend", lambda: storage)
    monkeypatch.setattr("app.services.account_service.get_storage_backend", lambda: storage)
    monkeypatch.setattr("app.api.v1.easy_lessons.get_storage_backend", lambda: storage)
    original_overrides = dict(app.dependency_overrides)
    async with engine.connect() as connection:
        transaction = await connection.begin()
        async with AsyncSession(
            bind=connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
        ) as db:
            user = User(
                password_hash="disabled-test-account",
                username=f"history_retention_{uuid4().hex}",
                nickname="历史保留测试",
            )
            db.add(user)
            await db.flush()
            outline = Outline(user_id=user.id, domain="保留历史测试")
            db.add(outline)
            await db.flush()
            kps = [
                KnowledgePoint(outline_id=outline.id, title=f"测试知识点{i}", chapter_index=0, order_index=i)
                for i in range(2)
            ]
            plan = Plan(user_id=user.id, outline_id=outline.id, daily_minutes=10)
            db.add_all([*kps, plan])
            await db.flush()
            question = Question(
                outline_id=outline.id,
                kp_id=kps[0].id,
                type="choice_single",
                content_json={
                    "stem": "历史题干",
                    "options": [{"label": "A", "text": "答案"}, {"label": "B", "text": "其他"}],
                },
                standard_answer="A",
                is_bookmarked=True,
            )
            unanswered = Question(
                outline_id=outline.id,
                kp_id=kps[0].id,
                content_json={"stem": "未答题"},
                standard_answer="A",
            )
            db.add_all([question, unanswered])
            await db.flush()
            session = Session(
                user_id=user.id, plan_id=plan.id, kp_queue=[str(kp.id) for kp in kps], current_question_id=question.id
            )
            review = Session(
                user_id=user.id, type="review", kp_queue=[str(kps[0].id)], pre_generated_question_id=question.id
            )
            db.add_all([session, review])
            await db.flush()
            response = Response(
                question_id=question.id, session_id=session.id, user_answer="A", final_verdict="ai_correct"
            )
            db.add(response)
            await db.flush()
            dispute = Dispute(response_id=response.id, dialogue_json=[{"role": "user", "content": "讲讲原理"}])
            listened = EasyLesson(
                user_id=user.id,
                outline_id=outline.id,
                kp_id=kps[0].id,
                kp_ids=[str(kp.id) for kp in kps],
                lesson_date=today(),
                status="ready",
                listened_at=now(),
                audio_filename="listened.mp3",
                script_text="保留课堂文稿",
                duration_seconds=60,
            )
            unused = EasyLesson(
                user_id=user.id,
                outline_id=outline.id,
                kp_id=kps[0].id,
                lesson_date=today() - timedelta(days=1),
                status="ready",
                audio_filename="unused.mp3",
            )
            db.add_all([dispute, listened, unused])
            await db.flush()
            for filename in ("listened.mp3", "listened.mp3.done", "unused.mp3", "unused.mp3.done"):
                (tmp_path / filename).write_bytes(b"audio")

            async def override_db():
                yield db

            app.dependency_overrides[get_db] = override_db
            app.dependency_overrides[get_current_user] = lambda: user
            try:
                async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                    yield locals()
            finally:
                app.dependency_overrides.clear()
                app.dependency_overrides.update(original_overrides)
        await transaction.rollback()


@pytest.mark.asyncio
async def test_deleted_target_history_remains_accessible(scenario):
    s = scenario
    client, db = s["client"], s["db"]
    outline_id, kp_id = s["outline"].id, s["kps"][0].id
    response_id, question_id, lesson_id = s["response"].id, s["question"].id, s["listened"].id
    result = await client.delete(f"/api/v1/outlines/{outline_id}")
    assert result.status_code == 200, result.text
    assert (await db.execute(select(Outline.id).where(Outline.id == outline_id))).first() is None
    assert (await db.execute(select(KnowledgePoint.id).where(KnowledgePoint.outline_id == outline_id))).first() is None
    assert (await db.execute(select(Plan.id).where(Plan.id == s["plan"].id))).first() is None
    assert s["session"].status == s["review"].status == "expired"
    assert s["session"].plan_id is None
    assert s["session"].current_question_id is None
    assert s["review"].pre_generated_question_id is None

    for params in ({}, {"is_bookmarked": True}, {"outline_id": str(outline_id)}, {"kp_id": str(kp_id)}):
        result = await client.get("/api/v1/history", params=params)
        assert result.status_code == 200, result.text
        assert result.json()["total"] == 1
        item = result.json()["items"][0]
        assert item["kp_title"] == "测试知识点0"
        assert item["outline_domain"] == "保留历史测试"
        assert item["is_bookmarked"] is True
    detail = await client.get(f"/api/v1/history/{response_id}")
    assert detail.json()["dispute_messages"][0]["content"] == "讲讲原理"
    for expected in (False, True):
        result = await client.post(f"/api/v1/history/{question_id}/bookmark")
        assert result.status_code == 200
        assert result.json()["is_bookmarked"] is expected

    result = await client.get("/api/v1/easy-lessons/listened")
    assert result.status_code == 200, result.text
    assert result.json()["total"] == 1
    assert result.json()["items"][0]["kp_titles"] == ["测试知识点0", "测试知识点1"]
    detail = await client.get(f"/api/v1/easy-lessons/{lesson_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["script_text"] == "保留课堂文稿"
    assert detail.json()["outline_domain"] == "保留历史测试"
    assert detail.json()["kp_id"] == str(kp_id)
    audio = await client.get(f"/api/v1/easy-lessons/{lesson_id}/audio")
    assert audio.status_code == 200
    assert audio.content == b"audio"
    assert (s["tmp_path"] / "listened.mp3.done").exists()
    assert not (s["tmp_path"] / "unused.mp3").exists()
    assert (await db.execute(select(EasyLesson.id).where(EasyLesson.id == s["unused"].id))).first() is None

    # Ownership must still protect all historical content after detaching its target.
    other_user = User(password_hash="disabled-test-account", id=uuid4(), username="unrelated")
    app.dependency_overrides[get_current_user] = lambda: other_user
    assert (await client.get("/api/v1/history")).json()["total"] == 0
    assert (await client.get("/api/v1/easy-lessons/listened")).json()["total"] == 0
    assert (await client.get(f"/api/v1/history/{response_id}")).status_code == 404
    assert (await client.post(f"/api/v1/history/{question_id}/bookmark")).status_code == 404
    assert (await client.get(f"/api/v1/easy-lessons/{lesson_id}")).status_code == 404
    assert (await client.get(f"/api/v1/easy-lessons/{lesson_id}/audio")).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("delete_target_first", [False, True])
async def test_account_deletion_removes_retained_history(scenario, delete_target_first):
    s = scenario
    db = s["db"]
    if delete_target_first:
        await outline_service.delete_outline(db, s["outline"].id, s["user"].id)
    await delete_account(db, s["user"])
    await db.flush()
    for model, ids in (
        (Question, [s["question"].id, s["unanswered"].id]),
        (Response, [s["response"].id]),
        (Dispute, [s["dispute"].id]),
        (EasyLesson, [s["listened"].id, s["unused"].id]),
        (User, [s["user"].id]),
    ):
        assert (await db.execute(select(model.id).where(model.id.in_(ids)))).all() == []
    assert not (s["tmp_path"] / "listened.mp3").exists()
    assert not (s["tmp_path"] / "listened.mp3.done").exists()
