"""大纲列表 kp_stats.answered 统计 (首页「继续学习」文案依据) 集成测试。

覆盖: has_answer_records 翻转的知识点被计入 answered — 首答错
(mastery_tag 仍为 unknown) 也能被识别为"已学过"。

约定: 纯 async; 每个测试前清理数据, 测试后释放连接池 (asyncpg 约定)。
"""

from uuid import uuid4

import pytest
import pytest_asyncio
from app.core.database import async_session_factory, engine
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.user import User
from app.services.outline_service import list_outlines_for_user
from sqlalchemy import delete, select

_TEST_USERNAME = "outline_answered_stat_user"


async def _purge_test_data() -> None:
    async with async_session_factory() as db:
        result = await db.execute(select(User).where(User.username == _TEST_USERNAME))
        user = result.scalar_one_or_none()
        if user is not None:
            outline_ids = select(Outline.id).where(Outline.user_id == user.id)
            await db.execute(delete(KnowledgePoint).where(KnowledgePoint.outline_id.in_(outline_ids)))
            await db.execute(delete(Outline).where(Outline.user_id == user.id))
            await db.execute(delete(User).where(User.id == user.id))
        await db.commit()


@pytest_asyncio.fixture(autouse=True)
async def _clean():
    await _purge_test_data()
    yield
    await _purge_test_data()
    await engine.dispose()


@pytest.mark.asyncio
async def test_answered_counts_kps_with_answer_records():
    async with async_session_factory() as db:
        user = User(password_hash="disabled-test-account", id=uuid4(), username=_TEST_USERNAME, nickname="answered统计")
        db.add(user)
        await db.flush()
        outline = Outline(id=uuid4(), user_id=user.id, domain="answered统计领域")
        db.add(outline)
        await db.flush()
        kp_new = KnowledgePoint(
            id=uuid4(),
            outline_id=outline.id,
            title="未答题",
            description="d",
            chapter_index=1,
            order_index=1,
            mastery_tag="unknown",
            has_answer_records=False,
        )
        # 首答错: mastery_tag 仍是 unknown, 但 has_answer_records 已翻转
        kp_wrong = KnowledgePoint(
            id=uuid4(),
            outline_id=outline.id,
            title="答错过",
            description="d",
            chapter_index=1,
            order_index=2,
            mastery_tag="unknown",
            has_answer_records=True,
        )
        kp_mastered = KnowledgePoint(
            id=uuid4(),
            outline_id=outline.id,
            title="已掌握",
            description="d",
            chapter_index=1,
            order_index=3,
            mastery_tag="mastered",
            has_answer_records=True,
        )
        db.add_all([kp_new, kp_wrong, kp_mastered])
        await db.commit()

        summaries = await list_outlines_for_user(db, user.id)

    assert len(summaries) == 1
    stats = summaries[0].kp_stats
    assert stats.total == 3
    assert stats.answered == 2  # has_answer_records 口径, 与掌握标签无关
    assert stats.mastered == 1
