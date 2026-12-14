"""Tests for the account deletion (注销账号) endpoint."""

from typing import Annotated
from uuid import uuid4

import pytest
import pytest_asyncio
from app.api.deps import get_current_user
from app.core.database import async_session_factory, engine, get_db
from app.main import app
from app.models.guided_outline import GuidedOutlineDraft, GuidedOutlineMessage
from app.models.knowledge_point import KnowledgePoint
from app.models.kp_snapshot import KpLearningSnapshot
from app.models.outline import Outline
from app.models.user import User
from fastapi import Depends
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

TEST_USERNAME = "deletion_test_user"


@pytest_asyncio.fixture(autouse=True)
async def _dispose_pool():
    """Dispose the connection pool after each test to avoid asyncpg reuse issues."""
    yield
    await engine.dispose()


async def _purge_test_user() -> None:
    """清理残留的测试用户(测试失败时的兜底)。"""
    async with async_session_factory() as db:
        result = await db.execute(select(User).where(User.username == TEST_USERNAME))
        leftover = result.scalar_one_or_none()
        if leftover is not None:
            outline_ids = select(Outline.id).where(Outline.user_id == leftover.id)
            await db.execute(delete(KpLearningSnapshot).where(KpLearningSnapshot.user_id == leftover.id))
            await db.execute(delete(KnowledgePoint).where(KnowledgePoint.outline_id.in_(outline_ids)))
            await db.execute(delete(Outline).where(Outline.user_id == leftover.id))
            # 引导草稿 (messages 走 DB 级联)
            await db.execute(delete(GuidedOutlineDraft).where(GuidedOutlineDraft.user_id == leftover.id))
            await db.delete(leftover)
            await db.commit()


@pytest_asyncio.fixture
async def test_user():
    """创建一次性测试用户及关联数据(不触碰预置的 alice/bob/charlie)。"""
    await _purge_test_user()

    async with async_session_factory() as db:
        user = User(password_hash="disabled-test-account", username=TEST_USERNAME, nickname="注销测试")
        db.add(user)
        await db.flush()

        outline = Outline(user_id=user.id, domain="注销测试领域")
        db.add(outline)
        await db.flush()
        kp = KnowledgePoint(id=uuid4(), outline_id=outline.id, title="注销测试知识点", chapter_index=1, order_index=1)
        db.add(kp)
        await db.flush()
        db.add(
            KpLearningSnapshot(
                id=uuid4(),
                user_id=user.id,
                kp_id=kp.id,
                summary="注销测试快照",
                summary_status="ready",
            )
        )
        guided_draft = GuidedOutlineDraft(user_id=user.id, status="active", revision=0)
        db.add(guided_draft)
        await db.flush()
        db.add(GuidedOutlineMessage(draft_id=guided_draft.id, role="ai", content="注销测试引导消息", seq=1))
        await db.commit()
        await db.refresh(user)
        user_id = user.id
        yield user_id

    await _purge_test_user()


async def _override_current_user(db: Annotated[AsyncSession, Depends(get_db)]) -> User:
    """用请求自身的会话重新加载用户, 保证 db.delete() 操作的是受管实例。"""
    result = await db.execute(select(User).where(User.username == TEST_USERNAME))
    return result.scalar_one()


@pytest.mark.asyncio
async def test_delete_account_removes_user_and_data(test_user):
    """注销后用户及关联数据全部删除。"""
    user_id = test_user

    app.dependency_overrides[get_current_user] = _override_current_user
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post("/api/v1/auth/delete-account")
            assert resp.status_code == 200, resp.text
            assert resp.json()["message"] == "账号已注销"
    finally:
        app.dependency_overrides.pop(get_current_user, None)

    # Verify: user and all associated rows are gone
    async with async_session_factory() as db:
        user_row = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
        assert user_row is None
        outline_rows = (await db.execute(select(Outline).where(Outline.user_id == user_id))).all()
        assert outline_rows == []
        # 知识点快照随账号删除 (kp FK 级联 + 用户级兜底)
        snap_rows = (await db.execute(select(KpLearningSnapshot).where(KpLearningSnapshot.user_id == user_id))).all()
        assert snap_rows == []
        # 引导草稿与消息随账号删除 (消息走 DB 级联)
        draft_rows = (await db.execute(select(GuidedOutlineDraft).where(GuidedOutlineDraft.user_id == user_id))).all()
        assert draft_rows == []
        orphan_msg = (
            (await db.execute(select(GuidedOutlineMessage).where(GuidedOutlineMessage.content == "注销测试引导消息")))
            .scalars()
            .all()
        )
        assert orphan_msg == []


@pytest.mark.asyncio
async def test_delete_account_requires_auth():
    """未登录调用注销接口返回 401。"""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/api/v1/auth/delete-account")
        assert resp.status_code == 401


@pytest.mark.asyncio
async def test_attachment_cleanup_survives_account_deletion_and_storage_failure(test_user, monkeypatch, tmp_path):
    from app.models.guided_outline import GuidedDraftFile, PendingStorageDeletion
    from app.services import account_service, attachment_processing
    from app.services.storage import LocalStorageBackend
    from sqlalchemy import func

    key = f"{uuid4()}.txt"
    storage = LocalStorageBackend(str(tmp_path))
    await storage.upload(key, b"original")
    monkeypatch.setattr(attachment_processing, "get_storage_backend", lambda _: storage)
    async with async_session_factory() as db:
        draft = await db.scalar(select(GuidedOutlineDraft).where(GuidedOutlineDraft.user_id == test_user))
        row = GuidedDraftFile(
            draft_id=draft.id, user_id=test_user, filename="笔记.txt", file_type="txt", storage_key=key
        )
        db.add(row)
        await db.commit()
        await attachment_processing.tombstone_file(db, row)
        await db.rollback()
        assert await db.get(PendingStorageDeletion, key) is None
        assert (tmp_path / key).read_bytes() == b"original"
        await account_service.delete_account(db, await db.get(User, test_user))
        await db.commit()
    async with async_session_factory() as db:
        assert await db.get(User, test_user) is None
        assert await db.get(PendingStorageDeletion, key) is not None
        from unittest.mock import AsyncMock

        with monkeypatch.context() as ctx:
            ctx.setattr(storage, "delete", AsyncMock(side_effect=OSError("暂不可用")))
            await attachment_processing._delete_queued_object(db, key)
            await db.commit()
        assert (tmp_path / key).exists()
        job = await db.get(PendingStorageDeletion, key)
        job.retry_at = func.now()
        await db.commit()
        await attachment_processing._delete_queued_object(db, key)
        await db.commit()
        assert not (tmp_path / key).exists()
        assert await db.get(PendingStorageDeletion, key) is None


@pytest.mark.asyncio
async def test_tombstone_marks_original_purged_only_after_storage_ack(test_user, monkeypatch, tmp_path):
    from app.models.guided_outline import GuidedDraftFile, PendingStorageDeletion
    from app.services import attachment_processing
    from app.services.storage import LocalStorageBackend

    storage = LocalStorageBackend(str(tmp_path))
    monkeypatch.setattr(attachment_processing, "get_storage_backend", lambda _: storage)
    key = f"{uuid4()}.txt"
    await storage.upload(key, b"text")
    async with async_session_factory() as db:
        draft = await db.scalar(select(GuidedOutlineDraft).where(GuidedOutlineDraft.user_id == test_user))
        row = GuidedDraftFile(
            draft_id=draft.id, user_id=test_user, filename="笔记.txt", file_type="txt", storage_key=key
        )
        db.add(row)
        await db.flush()
        await attachment_processing.tombstone_file(db, row)
        await db.commit()
        assert (await db.get(PendingStorageDeletion, key)).attachment_id == row.id
        assert row.storage_key == key and not row.original_purged
        await attachment_processing._delete_queued_object(db, key)
        await db.commit()
        await db.refresh(row)
        assert row.storage_key is None and row.original_purged
        assert not (tmp_path / key).exists()
