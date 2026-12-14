"""卡片对话摘要调度测试 (content_summary 第 4 个 item-summary 源)。

覆盖: claim 门槛五分支 / ready 同事务标脏+墓碑物理删 / updated_at 竞态丢弃 /
截断残留续 merge / attempts 耗尽墓碑保留 / generating 清扫 / tick 阶段顺序。
digest AI 调用 monkeypatch 为固定 schema 实例 (捕获 prompt)。
"""

import uuid
from datetime import timedelta

import pytest
import pytest_asyncio
from app.core.clock import now as clock_now
from app.core.database import async_session_factory, engine
from app.core.security import get_password_hash
from app.models.knowledge_card import CardChatConversation, CardChatMessage
from app.models.knowledge_point import KnowledgePoint
from app.models.kp_snapshot import KpLearningSnapshot
from app.models.outline import Outline
from app.models.user import User
from app.schemas.ai_response import CardChatDigestAIResponse
from app.services import card_chat, content_summary
from sqlalchemy import select, update

TEMP_PASSWORD = "tmp_pass_123"

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture(autouse=True)
async def _dispose_pool():
    yield
    await engine.dispose()


def _suffix() -> str:
    return uuid.uuid4().hex[:12]


@pytest_asyncio.fixture
async def env():
    username = f"tmp_cs_{_suffix()}"
    async with async_session_factory() as db:
        user = User(username=username, password_hash=get_password_hash(TEMP_PASSWORD), nickname=username)
        db.add(user)
        await db.flush()
        outline = Outline(
            id=uuid.uuid4(),
            user_id=user.id,
            domain=f"cs{_suffix()}",
            depth_type="basic",
            chapters_json=[],
            status="active",
            is_locked=True,
        )
        db.add(outline)
        await db.flush()
        kp = KnowledgePoint(
            id=uuid.uuid4(),
            outline_id=outline.id,
            chapter_index=0,
            title=f"摘要知识点{_suffix()}",
            description="d",
            order_index=0,
            mastery_tag="unknown",
        )
        db.add(kp)
        await db.commit()
        payload = {"user_id": user.id, "username": username, "kp_id": kp.id}
    yield payload
    from app.services.account_service import delete_account

    async with async_session_factory() as db:
        row = (await db.execute(select(User).where(User.id == payload["user_id"]))).scalar_one_or_none()
        if row is not None:
            await delete_account(db, row)
            await db.commit()


async def _make_conversation(env, *, msgs: list[tuple[int, str, str]], cleared: int = 0) -> uuid.UUID:
    """建对话行 + 消息行; msgs = [(seq, role, content)]。"""
    async with async_session_factory() as db:
        conv = CardChatConversation(
            id=uuid.uuid4(),
            kp_id=env["kp_id"],
            user_id=env["user_id"],
            cleared_upto_seq=cleared,
            next_seq=max([m[0] for m in msgs], default=0) + 1,
        )
        db.add(conv)
        await db.flush()
        for seq, role, content in msgs:
            db.add(CardChatMessage(conversation_id=conv.id, seq=seq, role=role, content=content))
        await db.commit()
        return conv.id


async def _conv(conv_id) -> CardChatConversation:
    async with async_session_factory() as db:
        return await db.get(CardChatConversation, conv_id)


async def _age(conv_id, minutes: int = 30) -> None:
    """把 updated_at 拨旧越过静默窗 (core update 绕过 onupdate)。"""
    async with async_session_factory() as db:
        await db.execute(
            update(CardChatConversation)
            .where(CardChatConversation.id == conv_id)
            .values(updated_at=clock_now() - timedelta(minutes=minutes))
        )
        await db.commit()


async def _run_stage() -> int:
    async with async_session_factory() as db:
        return await content_summary._run_card_chat_summaries(db)


def _stub_digest(monkeypatch, digest: str = "滚动 digest: 用户问了空安全并澄清。", fail: bool = False):
    prompts: list[str] = []

    async def fake_call(db, user_id, function_point, messages, schema, **kwargs):
        assert function_point == "card_chat_summary"
        prompts.append(messages[0]["content"])
        if fail:
            raise RuntimeError("桩抛错")
        return CardChatDigestAIResponse(digest=digest)

    monkeypatch.setattr(content_summary, "resolve_and_call_ai_json", fake_call)
    return prompts


# --- claim 门槛 ---


async def test_claim_requires_idle_window(env, monkeypatch):
    _stub_digest(monkeypatch)
    conv_id = await _make_conversation(env, msgs=[(1, "user", "什么是空安全?"), (2, "ai", "讲解…")])
    assert await _run_stage() == 0  # 未静默
    await _age(conv_id)
    assert await _run_stage() == 1
    conv = await _conv(conv_id)
    assert conv.summary_status == "ready"
    assert conv.summary_upto_seq == 2
    assert conv.summary.startswith("滚动 digest")


async def test_tombstone_only_claim_and_physical_delete(env, monkeypatch):
    """仅墓碑 (无水位线后新消息) 也认领; digest 消化后物理删除墓碑消息。"""
    prompts = _stub_digest(monkeypatch)
    conv_id = await _make_conversation(env, msgs=[(1, "user", "旧问题"), (2, "ai", "旧回答")], cleared=2)
    await _age(conv_id)
    assert await _run_stage() == 1
    assert "旧问题" in prompts[0]  # 墓碑段进入 digest 素材
    conv = await _conv(conv_id)
    assert conv.summary_status == "ready"
    async with async_session_factory() as db:
        rows = (
            (await db.execute(select(CardChatMessage).where(CardChatMessage.conversation_id == conv_id)))
            .scalars()
            .all()
        )
    assert rows == []  # seq <= min(cleared=2, upto=2) 已物理删
    # 同事务标脏快照
    async with async_session_factory() as db:
        snap = (
            await db.execute(select(KpLearningSnapshot).where(KpLearningSnapshot.user_id == env["user_id"]))
        ).scalar_one()
        assert snap.merge_pending is True


async def test_no_material_no_claim(env, monkeypatch):
    _stub_digest(monkeypatch)
    conv_id = await _make_conversation(env, msgs=[])
    await _age(conv_id)
    assert await _run_stage() == 0
    assert (await _conv(conv_id)).summary_status == "pending"


async def test_ready_not_reclaimable_until_stale(env, monkeypatch):
    _stub_digest(monkeypatch)
    conv_id = await _make_conversation(env, msgs=[(1, "user", "q"), (2, "ai", "a")])
    await _age(conv_id)
    assert await _run_stage() == 1
    # 新消息到达但未翻 stale (异常路径模拟): ready 行不可再认领
    async with async_session_factory() as db:
        db.add(CardChatMessage(conversation_id=conv_id, seq=3, role="user", content="q2"))
        await db.commit()
    await _age(conv_id)
    assert await _run_stage() == 0
    # 翻 stale 后重新认领 (新消息路径)
    from app.services.card_chat import _mark_card_chat_summary_stale

    async with async_session_factory() as db:
        conv = await db.get(CardChatConversation, conv_id)
        _mark_card_chat_summary_stale(conv)
        await db.commit()
    await _age(conv_id)
    assert await _run_stage() == 1
    assert (await _conv(conv_id)).summary_upto_seq == 3


# --- 竞态复核 ---


async def test_race_during_generation_discards_result(env, monkeypatch):
    """AI 调用期间有新消息 (updated_at 变化) → 丢弃结果回 pending, 不删消息。"""
    state = {"conv_id": None}

    async def fake_call(db, user_id, function_point, messages, schema, **kwargs):
        # 模拟并发: 另一会话追加消息 (触碰 conversation 行)
        async with async_session_factory() as other:
            other.add(CardChatMessage(conversation_id=state["conv_id"], seq=3, role="user", content="并发消息"))
            await other.execute(
                update(CardChatConversation)
                .where(CardChatConversation.id == state["conv_id"])
                .values(next_seq=CardChatConversation.next_seq + 1, updated_at=clock_now())
            )
            await other.commit()
        return CardChatDigestAIResponse(digest="过期 digest")

    monkeypatch.setattr(content_summary, "resolve_and_call_ai_json", fake_call)
    conv_id = await _make_conversation(env, msgs=[(1, "user", "q"), (2, "ai", "a")])
    state["conv_id"] = conv_id
    await _age(conv_id)
    assert await _run_stage() == 0
    conv = await _conv(conv_id)
    assert conv.summary_status == "pending"
    assert conv.summary is None
    assert conv.summary_upto_seq == 0
    async with async_session_factory() as db:
        rows = (
            (await db.execute(select(CardChatMessage).where(CardChatMessage.conversation_id == conv_id)))
            .scalars()
            .all()
        )
    assert len(rows) == 3  # 未物理删


# --- 截断残留 ---


async def test_truncated_backlog_continues_next_window(env, monkeypatch):
    prompts = _stub_digest(monkeypatch)
    # 单条先截 1000 字, 用模块常量收紧总 cap 制造截断残留
    monkeypatch.setattr(card_chat, "_DIGEST_MAX_CHARS", 2500)
    msgs = [(i, "user", "x" * 9000) for i in range(1, 4)]
    conv_id = await _make_conversation(env, msgs=msgs)
    await _age(conv_id)
    assert await _run_stage() == 1
    conv = await _conv(conv_id)
    assert conv.summary_upto_seq == 2  # 第三条超 cap 留下轮
    assert conv.summary_status == "pending"
    await _age(conv_id)
    assert await _run_stage() == 1
    conv = await _conv(conv_id)
    assert conv.summary_upto_seq == 3
    assert conv.summary_status == "ready"
    assert len(prompts) == 2


# --- attempts 上限 ---


async def test_attempts_cap_stops_and_tombstones_retained(env, monkeypatch):
    _stub_digest(monkeypatch, fail=True)
    conv_id = await _make_conversation(env, msgs=[(1, "user", "q"), (2, "ai", "a")], cleared=2)
    for _ in range(3):
        await _age(conv_id)
        await _run_stage()
    conv = await _conv(conv_id)
    assert conv.summary_status == "failed"
    assert conv.summary_attempts == 3
    await _age(conv_id)
    assert await _run_stage() == 0  # 上限后不再认领
    async with async_session_factory() as db:
        rows = (
            (await db.execute(select(CardChatMessage).where(CardChatMessage.conversation_id == conv_id)))
            .scalars()
            .all()
        )
    assert len(rows) == 2  # 墓碑保留隐藏, 不物理删


# --- 清扫与 tick 顺序 ---


async def test_sweep_stale_generating(env):
    conv_id = await _make_conversation(env, msgs=[(1, "user", "q")])
    async with async_session_factory() as db:
        await db.execute(
            update(CardChatConversation)
            .where(CardChatConversation.id == conv_id)
            .values(summary_status="generating", updated_at=clock_now() - timedelta(minutes=30))
        )
        await db.commit()
    async with async_session_factory() as db:
        await content_summary._sweep_stale_generating(db)
    assert (await _conv(conv_id)).summary_status == "pending"


async def test_tick_stage_order(monkeypatch):
    order: list[str] = []

    async def recorder(name):
        async def fake(db):
            order.append(name)
            return 0

        return fake

    for name in (
        "_sweep_stale_generating",
        "_run_voice_chat_summaries",
        "_run_lesson_summaries",
        "_run_dispute_summaries",
        "_run_card_chat_summaries",
        "run_lesson_chat_summaries",
    ):
        monkeypatch.setattr(content_summary, name, await recorder(name))
    monkeypatch.setattr(content_summary, "run_snapshot_merges", await recorder("run_snapshot_merges"))
    await content_summary.tick()
    assert order == [
        "_sweep_stale_generating",
        "_run_voice_chat_summaries",
        "_run_lesson_summaries",
        "_run_dispute_summaries",
        "_run_card_chat_summaries",
        "run_lesson_chat_summaries",
        "run_snapshot_merges",
    ]
