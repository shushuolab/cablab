"""学习偏好注入块 (learning_preferences.build_preference_block) 的 DB 级测试。

种子数据直接走 ORM(不依赖 AI): 一个 alice 的大纲 + 两个知识点,
分别覆盖 NULL 偏好 -> 空串、目标级+知识点级渲染、所有权过滤、多 KP 预算。
"""

from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from app.core.database import async_session_factory, engine
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.user import User
from app.services.learning_preferences import build_preference_block
from sqlalchemy import delete, select

_TAG = "pref-test-outline"


@pytest_asyncio.fixture(autouse=True)
async def _dispose_pool():
    yield
    await engine.dispose()


@pytest_asyncio.fixture
async def seeded():
    """建一个带偏好的大纲与两个 KP; setup 时清理残留(不在 teardown 访问 DB,
    避免晚于 engine.dispose() 的连接归还污染下一个测试)。返回 (user_id, outline_id, kp1, kp2)。"""
    async with async_session_factory() as db:
        # 清理残留
        old = await db.execute(select(Outline.id).where(Outline.domain == _TAG))
        for (oid,) in old.all():
            await db.execute(delete(KnowledgePoint).where(KnowledgePoint.outline_id == oid))
        await db.execute(delete(Outline).where(Outline.domain == _TAG))

        alice = (await db.execute(select(User).where(User.username == "alice"))).scalar_one()
        outline = Outline(
            id=uuid4(),
            user_id=alice.id,
            domain=_TAG,
            learning_preferences={
                "style_tags": ["轻松幽默", "多举例子"],
                "style_note": "题目别太严肃",
                "general_notes": ["我记性差"],
            },
        )
        db.add(outline)
        # 模型间无 ORM relationship, mapper 不感知 FK 依赖, 必须先 flush outline
        await db.flush()
        kp1 = KnowledgePoint(
            id=uuid4(),
            outline_id=outline.id,
            chapter_index=0,
            title="气与提子",
            order_index=0,
            user_note="多讲实战例子",
        )
        kp2 = KnowledgePoint(id=uuid4(), outline_id=outline.id, chapter_index=0, title="棋盘坐标", order_index=1)
        db.add_all([kp1, kp2])
        await db.commit()
        yield alice.id, outline.id, kp1.id, kp2.id

        # teardown 先于 _dispose_pool 执行(LIFO), 此处访问 DB 安全;
        # 不清理会在共享开发库留下 draft 大纲, 污染首页与人工验证
        await db.execute(delete(KnowledgePoint).where(KnowledgePoint.outline_id == outline.id))
        await db.execute(delete(Outline).where(Outline.id == outline.id))
        await db.commit()


@pytest.mark.asyncio
async def test_block_renders_outline_and_kp_prefs(seeded):
    user_id, _outline_id, kp1, _kp2 = seeded
    async with async_session_factory() as db:
        block = await build_preference_block(db, user_id, kp1)
    assert block.startswith("\n## Learner Preferences")
    assert block.endswith("</learning_preferences>\n")
    assert "Style tags: 轻松幽默, 多举例子" in block
    assert "Style note: 题目别太严肃" in block
    assert "- 我记性差" in block
    assert "- 「气与提子」: 多讲实战例子" in block
    # 未标记的 KP 不出现
    assert "棋盘坐标" not in block


@pytest.mark.asyncio
async def test_block_without_kp_prefs_renders_outline_only(seeded):
    user_id, _outline_id, _kp1, kp2 = seeded
    async with async_session_factory() as db:
        block = await build_preference_block(db, user_id, kp2)
    assert "Style tags:" in block
    assert "Knowledge-point wishes:" not in block


@pytest.mark.asyncio
async def test_block_multi_kp(seeded):
    user_id, _outline_id, kp1, kp2 = seeded
    async with async_session_factory() as db:
        block = await build_preference_block(db, user_id, [kp1, kp2])
    assert "- 「气与提子」: 多讲实战例子" in block
    assert "棋盘坐标" not in block


@pytest.mark.asyncio
async def test_block_empty_when_no_prefs(seeded):
    """把偏好清成 NULL 后渲染为空串(自由输入路径逐字节中性的保证)。"""
    user_id, outline_id, kp1, _kp2 = seeded
    async with async_session_factory() as db:
        outline = (await db.execute(select(Outline).where(Outline.id == outline_id))).scalar_one()
        outline.learning_preferences = None
        kp = (await db.execute(select(KnowledgePoint).where(KnowledgePoint.id == kp1))).scalar_one()
        kp.user_note = None
        await db.commit()
    async with async_session_factory() as db:
        block = await build_preference_block(db, user_id, kp1)
    assert block == ""


@pytest.mark.asyncio
async def test_block_ownership_filter(seeded):
    """其他用户查询同一 KP 时不渲染(所有权过滤)。"""
    _user_id, _outline_id, kp1, _kp2 = seeded
    async with async_session_factory() as db:
        bob = (await db.execute(select(User).where(User.username == "bob"))).scalar_one()
        block = await build_preference_block(db, bob.id, kp1)
    assert block == ""


@pytest.mark.asyncio
async def test_block_unknown_kp(seeded):
    user_id, _outline_id, _kp1, _kp2 = seeded
    async with async_session_factory() as db:
        block = await build_preference_block(db, user_id, uuid4())
    assert block == ""
    assert await build_preference_block(db, user_id, []) == ""
    assert isinstance(UUID(str(user_id)), UUID)


@pytest.mark.asyncio
async def test_lesson_style_only_when_no_explicit_preference(seeded):
    user_id, oid, kp1, kp2 = seeded
    async with async_session_factory() as db:
        outline = await db.get(Outline, oid)
        outline.learning_preferences = {"ai_notes": ["仅用官方资料"]}
        await db.flush()
        normal = await build_preference_block(db, user_id, kp2)
        lesson = await build_preference_block(db, user_id, kp2, lesson_style=True)
        explicit = await build_preference_block(db, user_id, kp1, lesson_style=True)
        assert "Adaptive lesson presentation" not in normal
        assert "Adaptive lesson presentation" in lesson
        assert "仅用官方资料" in lesson
        assert "Adaptive lesson presentation" not in explicit
        assert outline.learning_preferences == {"ai_notes": ["仅用官方资料"]}
