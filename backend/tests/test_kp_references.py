"""参考链接注入块 (kp_references.build_reference_links_block) 的 DB 级测试。

种子数据直接走 ORM(不依赖 AI): 一个 alice 的大纲 + 两个知识点,
覆盖 NULL 链接 -> 空串、渲染期规范化(垃圾条目过滤)、所有权过滤、
多 KP 顺序与标题前缀。测试模式与 test_learning_preferences.py 一致。
"""

from uuid import uuid4

import pytest
import pytest_asyncio
from app.core.database import async_session_factory, engine
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.user import User
from app.services.kp_references import build_reference_links_block
from sqlalchemy import delete, select

_TAG = "kp-refs-test-outline"


@pytest_asyncio.fixture(autouse=True)
async def _dispose_pool():
    yield
    await engine.dispose()


@pytest_asyncio.fixture
async def seeded():
    """建一个大纲与两个 KP: kp1 带链接(含垃圾/重复条目), kp2 为 NULL。
    setup 时清理残留(不在 teardown 之外访问 DB)。返回 (user_id, outline_id, kp1, kp2)。"""
    async with async_session_factory() as db:
        old = await db.execute(select(Outline.id).where(Outline.domain == _TAG))
        for (oid,) in old.all():
            await db.execute(delete(KnowledgePoint).where(KnowledgePoint.outline_id == oid))
        await db.execute(delete(Outline).where(Outline.domain == _TAG))

        alice = (await db.execute(select(User).where(User.username == "alice"))).scalar_one()
        outline = Outline(id=uuid4(), user_id=alice.id, domain=_TAG)
        db.add(outline)
        # 模型间无 ORM relationship, mapper 不感知 FK 依赖, 必须先 flush outline
        await db.flush()
        kp1 = KnowledgePoint(
            id=uuid4(),
            outline_id=outline.id,
            chapter_index=0,
            title="气与提子",
            order_index=0,
            reference_links=[
                {"url": "https://weiqi.example.com/joseki", "note": "定式变化谱, 出题涉及最新定式时用"},
                {"url": "https://weiqi.example.com/joseki", "note": "重复条目, 应被去重"},
                {"url": "ftp://bad.example.com", "note": "非 http, 应被过滤"},
                "junk-entry",
                {"note": "没有 url, 应被过滤"},
                {"url": "https://news.example.com/go-ai", "note": "围棋 AI 最新动态"},
            ],
        )
        kp2 = KnowledgePoint(id=uuid4(), outline_id=outline.id, chapter_index=0, title="棋盘坐标", order_index=1)
        db.add_all([kp1, kp2])
        await db.commit()
        yield alice.id, outline.id, kp1.id, kp2.id

        # teardown 先于 _dispose_pool 执行(LIFO), 此处访问 DB 安全
        await db.execute(delete(KnowledgePoint).where(KnowledgePoint.outline_id == outline.id))
        await db.execute(delete(Outline).where(Outline.id == outline.id))
        await db.commit()


@pytest.mark.asyncio
async def test_block_renders_normalized_refs(seeded):
    user_id, _outline_id, kp1, _kp2 = seeded
    async with async_session_factory() as db:
        block = await build_reference_links_block(db, user_id, kp1)
    assert block.startswith("\n## Reference Links")
    assert block.endswith("</reference_links>\n")
    assert "https://weiqi.example.com/joseki — 定式变化谱, 出题涉及最新定式时用" in block
    assert "https://news.example.com/go-ai — 围棋 AI 最新动态" in block
    # 垃圾与重复条目在渲染期被规范化掉
    assert block.count("https://weiqi.example.com/joseki") == 1
    assert "ftp://" not in block
    assert "junk-entry" not in block
    # 单 KP 渲染不加标题前缀
    assert "「气与提子」" not in block


@pytest.mark.asyncio
async def test_block_empty_for_null_refs(seeded):
    user_id, _outline_id, _kp1, kp2 = seeded
    async with async_session_factory() as db:
        assert await build_reference_links_block(db, user_id, kp2) == ""


@pytest.mark.asyncio
async def test_block_empty_for_unknown_kp_and_empty_input(seeded):
    user_id, _outline_id, _kp1, _kp2 = seeded
    async with async_session_factory() as db:
        assert await build_reference_links_block(db, user_id, uuid4()) == ""
        assert await build_reference_links_block(db, user_id, []) == ""


@pytest.mark.asyncio
async def test_block_ownership_filter(seeded):
    _user_id, _outline_id, kp1, _kp2 = seeded
    async with async_session_factory() as db:
        bob = (await db.execute(select(User).where(User.username == "bob"))).scalar_one()
        assert await build_reference_links_block(db, bob.id, kp1) == ""


@pytest.mark.asyncio
async def test_block_multi_kp_order_and_prefix(seeded):
    """多 KP: 保持输入顺序 (主 KP 在前), 两个 KP 都有链接时行内加「标题」前缀。"""
    user_id, _outline_id, kp1, kp2 = seeded
    async with async_session_factory() as db:
        kp2_row = (await db.execute(select(KnowledgePoint).where(KnowledgePoint.id == kp2))).scalar_one()
        kp2_row.reference_links = [{"url": "https://coords.example.com", "note": "坐标口诀"}]
        await db.commit()
    async with async_session_factory() as db:
        block = await build_reference_links_block(db, user_id, [kp2, kp1])
    lines = [ln for ln in block.splitlines() if ln.startswith("- ")]
    assert lines[0].startswith("- 「棋盘坐标」 https://coords.example.com")
    assert any(ln.startswith("- 「气与提子」 https://weiqi.example.com/joseki") for ln in lines[1:])
