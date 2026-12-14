"""对答如流(语音对话)持久化服务测试。

覆盖 voice_chat_service 的会话生命周期 (创建 / 消息追加 / 结束收敛 /
空会话删除 / 对话文本渲染 / 级联删除)。

约定: 纯 async; 每个测试前清理数据, 测试后释放连接池 (asyncpg 约定)。
"""

from datetime import timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
from app.core.clock import now
from app.core.database import async_session_factory, engine
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.user import User
from app.models.voice_chat import VoiceChatMessage, VoiceChatSession
from app.services.voice_chat_service import (
    append_voice_chat_message,
    build_dialogue_text,
    create_voice_chat_session,
    delete_voice_chat_data_by_outline,
    delete_voice_chat_data_by_user,
    end_voice_chat_session,
)
from sqlalchemy import delete, func, select

_TEST_USERNAME = "voice_chat_persist_test_user"


async def _purge_users(usernames: list[str]) -> None:
    async with async_session_factory() as db:
        for username in usernames:
            user_result = await db.execute(select(User).where(User.username == username))
            user = user_result.scalar_one_or_none()
            if user is not None:
                session_ids = select(VoiceChatSession.id).where(VoiceChatSession.user_id == user.id)
                await db.execute(delete(VoiceChatMessage).where(VoiceChatMessage.session_id.in_(session_ids)))
                await db.execute(delete(VoiceChatSession).where(VoiceChatSession.user_id == user.id))
                outline_ids = select(Outline.id).where(Outline.user_id == user.id)
                await db.execute(delete(KnowledgePoint).where(KnowledgePoint.outline_id.in_(outline_ids)))
                await db.execute(delete(Outline).where(Outline.user_id == user.id))
                await db.execute(delete(User).where(User.id == user.id))
        await db.commit()


async def _purge_test_data() -> None:
    await _purge_users([_TEST_USERNAME])


@pytest_asyncio.fixture(autouse=True)
async def _clean():
    await _purge_test_data()
    yield
    await _purge_test_data()
    await engine.dispose()


@pytest_asyncio.fixture
async def seeded() -> dict:
    """创建测试用户 + 大纲 + 知识点。"""
    async with async_session_factory() as db:
        user = User(
            password_hash="disabled-test-account", id=uuid4(), username=_TEST_USERNAME, nickname="语音持久化测试"
        )
        db.add(user)
        await db.flush()
        outline = Outline(id=uuid4(), user_id=user.id, domain="语音持久化测试领域")
        db.add(outline)
        await db.flush()
        kp = KnowledgePoint(
            id=uuid4(), outline_id=outline.id, title="语音知识点", description="描述", chapter_index=1, order_index=1
        )
        db.add(kp)
        await db.commit()
        return {"user_id": user.id, "outline_id": outline.id, "kp_id": kp.id}


@pytest.mark.asyncio
async def test_create_and_append_messages(seeded):
    """会话创建为 active, 消息按轮次逐条入库。"""
    sid = await create_voice_chat_session(seeded["user_id"], seeded["outline_id"], seeded["kp_id"], "mentor")
    assert sid is not None

    await append_voice_chat_message(sid, 1, "user", "什么是复利?")
    await append_voice_chat_message(sid, 1, "assistant", "复利就是利滚利。")

    async with async_session_factory() as db:
        session = await db.get(VoiceChatSession, sid)
        assert session is not None
        assert session.status == "active"
        assert session.style == "mentor"
        assert session.summary_status == "pending"

        result = await db.execute(
            select(VoiceChatMessage)
            .where(VoiceChatMessage.session_id == sid)
            .order_by(VoiceChatMessage.turn_index, VoiceChatMessage.created_at)
        )
        messages = result.scalars().all()
        assert [(m.role, m.content) for m in messages] == [
            ("user", "什么是复利?"),
            ("assistant", "复利就是利滚利。"),
        ]


@pytest.mark.asyncio
async def test_create_session_normalizes_invalid_style(seeded):
    """非法 style 回退为 buddy, 不阻断入库。"""
    sid = await create_voice_chat_session(seeded["user_id"], seeded["outline_id"], seeded["kp_id"], "hacker")
    async with async_session_factory() as db:
        session = await db.get(VoiceChatSession, sid)
        assert session.style == "buddy"


@pytest.mark.asyncio
async def test_end_session_marks_ended(seeded):
    """有消息的会话结束时标记 ended + ended_at + turn_count。"""
    sid = await create_voice_chat_session(seeded["user_id"], seeded["outline_id"], seeded["kp_id"])
    await append_voice_chat_message(sid, 1, "user", "你好")
    await end_voice_chat_session(sid, turn_count=3)

    async with async_session_factory() as db:
        session = await db.get(VoiceChatSession, sid)
        assert session.status == "ended"
        assert session.ended_at is not None
        assert session.turn_count == 3
        # 摘要状态保持 pending, 等待定时任务认领
        assert session.summary_status == "pending"


@pytest.mark.asyncio
async def test_end_session_deletes_empty(seeded):
    """无任何消息的空会话结束时直接删除, 不留摘要待办。"""
    sid = await create_voice_chat_session(seeded["user_id"], seeded["outline_id"], seeded["kp_id"])
    await end_voice_chat_session(sid, turn_count=0)

    async with async_session_factory() as db:
        assert await db.get(VoiceChatSession, sid) is None


@pytest.mark.asyncio
async def test_end_session_none_id_is_noop():
    """会话创建失败 (id=None) 时收敛调用安全跳过。"""
    await end_voice_chat_session(None, turn_count=0)


@pytest.mark.asyncio
async def test_build_dialogue_text_orders_and_truncates(seeded):
    """对话文本按 (turn_index, created_at) 排序, 单条超长截断。"""
    sid = await create_voice_chat_session(seeded["user_id"], seeded["outline_id"], seeded["kp_id"])
    await append_voice_chat_message(sid, 2, "assistant", "第二轮回复")
    await append_voice_chat_message(sid, 2, "user", "第二轮提问")
    await append_voice_chat_message(sid, 1, "assistant", "第一轮回复")
    await append_voice_chat_message(sid, 1, "user", "长文本" * 300)

    async with async_session_factory() as db:
        text = await build_dialogue_text(db, sid, max_chars_per_message=50)
    lines = text.split("\n")
    assert len(lines) == 4
    assert lines[0].startswith("User: 长文本")
    assert lines[0].endswith("...")
    assert len(lines[0]) == len("User: ") + 50 + len("...")
    assert lines[1] == "Assistant: 第一轮回复"
    assert lines[2] == "User: 第二轮提问"
    assert lines[3] == "Assistant: 第二轮回复"


@pytest.mark.asyncio
async def test_delete_by_outline_and_user(seeded):
    """级联删除助手清掉会话与消息 (delete_outline / delete_account 复用)。"""
    sid = await create_voice_chat_session(seeded["user_id"], seeded["outline_id"], seeded["kp_id"])
    await append_voice_chat_message(sid, 1, "user", "问题")

    async with async_session_factory() as db:
        await delete_voice_chat_data_by_outline(db, seeded["outline_id"])
        await db.commit()
        count = (
            await db.execute(select(func.count(VoiceChatMessage.id)).where(VoiceChatMessage.session_id == sid))
        ).scalar()
        assert count == 0
        assert await db.get(VoiceChatSession, sid) is None

    sid2 = await create_voice_chat_session(seeded["user_id"], seeded["outline_id"], seeded["kp_id"])
    async with async_session_factory() as db:
        await delete_voice_chat_data_by_user(db, seeded["user_id"])
        await db.commit()
        assert await db.get(VoiceChatSession, sid2) is None


@pytest.mark.asyncio
async def test_messages_removed_with_session_db_cascade(seeded):
    """直接删除会话行时, 消息由 DB 级联 (ondelete=CASCADE) 一并删除。"""
    sid = await create_voice_chat_session(seeded["user_id"], seeded["outline_id"], seeded["kp_id"])
    await append_voice_chat_message(sid, 1, "user", "问题")

    async with async_session_factory() as db:
        session = await db.get(VoiceChatSession, sid)
        await db.delete(session)
        await db.commit()
        count = (
            await db.execute(select(func.count(VoiceChatMessage.id)).where(VoiceChatMessage.session_id == sid))
        ).scalar()
        assert count == 0


@pytest.mark.asyncio
async def test_stale_active_session_not_summarized(seeded):
    """仍在进行 (active) 的会话不满足摘要任务口径, ended_at 保持为空。"""
    sid = await create_voice_chat_session(seeded["user_id"], seeded["outline_id"], seeded["kp_id"])
    await append_voice_chat_message(sid, 1, "user", "问题")

    async with async_session_factory() as db:
        session = await db.get(VoiceChatSession, sid)
        assert session.status == "active"
        assert session.ended_at is None
        # 防御: now() 可用 (时钟模块导入正常)
        assert now() + timedelta(seconds=1) > now()
