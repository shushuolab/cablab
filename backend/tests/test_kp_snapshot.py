"""知识点学习快照服务测试 (kp_snapshot)。

覆盖: 贪心准入纯函数 / 标脏 upsert 三态 / 会话级标脏 / prompt 注入块 /
合并 happy path 与水位线推进 / 积压截断续合并 / 失败重试与尝试上限 /
无材料跳过 / 孤儿补建 / 卡死清扫 / 出题要求滚动列表 (整合写入 / 上一版渲染 /
字段缺失保留旧值)。

monkeypatch `kp_snapshot.resolve_and_call_ai_json` 返回固定 schema 实例。
约定: 纯 async; 每个测试前清理数据, 测试后释放连接池 (asyncpg 约定)。
"""

from datetime import timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
from app.core.clock import now
from app.core.database import async_session_factory, engine
from app.models.dispute import Dispute
from app.models.easy_lesson import EasyLesson
from app.models.knowledge_card import CardChatConversation, CardChatMessage, KpKnowledgeCard
from app.models.knowledge_point import KnowledgePoint
from app.models.kp_snapshot import KpLearningSnapshot
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.question import Question
from app.models.response import Response
from app.models.session import Session
from app.models.user import User
from app.models.voice_chat import VoiceChatMessage, VoiceChatSession
from app.schemas.ai_response import KpSnapshotMergeAIResponse
from app.services import kp_snapshot
from sqlalchemy import delete, select

_TEST_USERNAME = "kp_snapshot_test_user"

_FAKE_MERGED = "掌握趋势: 向好\n薄弱点与误区: 计息基数\n已覆盖内容: 复利基础\n未解决疑惑: 暂无"


async def _purge_users(usernames: list[str]) -> None:
    async with async_session_factory() as db:
        for username in usernames:
            user_result = await db.execute(select(User).where(User.username == username))
            user = user_result.scalar_one_or_none()
            if user is not None:
                session_sel = select(Session.id).where(Session.user_id == user.id)
                await db.execute(
                    delete(Dispute).where(
                        Dispute.response_id.in_(select(Response.id).where(Response.session_id.in_(session_sel)))
                    )
                )
                await db.execute(delete(Response).where(Response.session_id.in_(session_sel)))
                await db.execute(delete(Session).where(Session.user_id == user.id))
                outline_ids = select(Outline.id).where(Outline.user_id == user.id)
                await db.execute(delete(Question).where(Question.outline_id.in_(outline_ids)))
                await db.execute(delete(Plan).where(Plan.user_id == user.id))
                vc_ids = select(VoiceChatSession.id).where(VoiceChatSession.user_id == user.id)
                await db.execute(delete(VoiceChatMessage).where(VoiceChatMessage.session_id.in_(vc_ids)))
                await db.execute(delete(VoiceChatSession).where(VoiceChatSession.user_id == user.id))
                await db.execute(delete(EasyLesson).where(EasyLesson.user_id == user.id))
                await db.execute(delete(KpLearningSnapshot).where(KpLearningSnapshot.user_id == user.id))
                conv_ids = select(CardChatConversation.id).where(CardChatConversation.user_id == user.id)
                await db.execute(delete(CardChatMessage).where(CardChatMessage.conversation_id.in_(conv_ids)))
                await db.execute(delete(CardChatConversation).where(CardChatConversation.user_id == user.id))
                await db.execute(delete(KpKnowledgeCard).where(KpKnowledgeCard.user_id == user.id))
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
async def base() -> dict:
    """用户 + 大纲 + 知识点 + 计划 + 已完成会话 + 题目 (答题记录由各测试按需添加)。"""
    async with async_session_factory() as db:
        user = User(password_hash="disabled-test-account", id=uuid4(), username=_TEST_USERNAME, nickname="快照测试")
        db.add(user)
        await db.flush()
        outline = Outline(id=uuid4(), user_id=user.id, domain="快照测试领域")
        db.add(outline)
        await db.flush()
        kp = KnowledgePoint(
            id=uuid4(), outline_id=outline.id, title="快照知识点", description="描述", chapter_index=1, order_index=1
        )
        db.add(kp)
        await db.flush()
        plan = Plan(id=uuid4(), outline_id=outline.id, user_id=user.id, status="active", daily_minutes=30)
        db.add(plan)
        await db.flush()
        session = Session(
            id=uuid4(),
            plan_id=plan.id,
            user_id=user.id,
            started_at=now(),
            status="completed",
            kp_queue=[str(kp.id)],
        )
        db.add(session)
        await db.flush()
        question = Question(
            id=uuid4(),
            outline_id=outline.id,
            kp_id=kp.id,
            content_json={
                "stem": "复利的计息基数是什么?",
                "options": [{"label": "A", "text": "仅本金"}, {"label": "B", "text": "本金加利息"}],
                "correct_answer": "B",
            },
            standard_answer="B",
        )
        db.add(question)
        await db.commit()
        return {
            "user_id": user.id,
            "outline_id": outline.id,
            "kp_id": kp.id,
            "plan_id": plan.id,
            "session_id": session.id,
            "question_id": question.id,
        }


def _patch_merge_ai(monkeypatch, *, fail_times: int = 0, requirements: list[str] | None = None):
    """monkeypatch 快照合并 AI 调用 (JSON 通道); 返回捕获的 prompt 列表。

    fail_times 控制前 N 次抛异常; requirements 为合并输出的出题要求列表
    (默认 None = 字段缺失, 旧值保留)。
    """
    prompts: list[str] = []
    state = {"calls": 0}

    async def fake_call(db, user_id, function_point, messages, **kwargs):
        assert function_point == "kp_snapshot_update"
        prompts.append(messages[0]["content"])
        state["calls"] += 1
        if state["calls"] <= fail_times:
            raise RuntimeError("模拟合并故障")
        return KpSnapshotMergeAIResponse(snapshot=f"  {_FAKE_MERGED}  ", question_requirements=requirements)

    monkeypatch.setattr(kp_snapshot, "resolve_and_call_ai_json", fake_call)
    return prompts


async def _add_response(base: dict, user_answer: str, answered_at) -> None:
    async with async_session_factory() as db:
        question = Question(
            outline_id=base["outline_id"],
            kp_id=base["kp_id"],
            type="choice_single",
            content_json={
                "stem": "复利的计息基数是什么？",
                "options": [{"label": "A", "text": user_answer}, {"label": "B", "text": "本金加利息"}],
            },
            standard_answer="B",
        )
        db.add(question)
        await db.flush()
        db.add(
            Response(
                id=uuid4(),
                question_id=question.id,
                session_id=base["session_id"],
                user_answer="A",
                ai_grading_json={"correct": False},
                final_verdict="ai_incorrect",
                answered_at=answered_at,
            )
        )
        await db.commit()


async def _add_ready_voice_chat(base: dict, summary: str, generated_at) -> None:
    async with async_session_factory() as db:
        chat = VoiceChatSession(
            id=uuid4(),
            user_id=base["user_id"],
            outline_id=base["outline_id"],
            kp_id=base["kp_id"],
            style="buddy",
            status="ended",
            turn_count=2,
            ended_at=generated_at,
            summary_status="ready",
            summary=summary,
            summary_generated_at=generated_at,
        )
        db.add(chat)
        await db.commit()


async def _get_snapshot(base: dict) -> KpLearningSnapshot | None:
    async with async_session_factory() as db:
        result = await db.execute(
            select(KpLearningSnapshot).where(
                KpLearningSnapshot.user_id == base["user_id"], KpLearningSnapshot.kp_id == base["kp_id"]
            )
        )
        return result.scalar_one_or_none()


async def _run_merges() -> int:
    async with async_session_factory() as db:
        return await kp_snapshot.run_snapshot_merges(db)


# ---------------------------------------------------------------------------
# 纯函数: 贪心准入
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_admit_pure():
    """按时间升序贪心准入: 超限即停, 至少保留 1 条, 返回最后准入时间戳。"""
    t0 = now()
    items = [(t0 + timedelta(minutes=i), f"item-{i}-" + "x" * 50) for i in range(4)]

    kept, last_ts = kp_snapshot._admit(items, cap=120)
    assert len(kept) == 2  # 58 + 2 + 58 = 118 <= 120, 第三条超限
    assert kept[0].startswith("item-0")
    assert last_ts == items[1][0]

    # 单条超限也至少保留 1 条
    kept, last_ts = kp_snapshot._admit(items, cap=10)
    assert len(kept) == 1
    assert last_ts == items[0][0]

    kept, last_ts = kp_snapshot._admit([], cap=100)
    assert kept == []
    assert last_ts is None


# ---------------------------------------------------------------------------
# 标脏
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mark_dirty_insert_and_conflict(base):
    """upsert: 首次插入 pending 行; 再次标脏重置 attempts, skipped 翻回 pending。"""
    async with async_session_factory() as db:
        await kp_snapshot.mark_snapshot_dirty(db, base["user_id"], base["kp_id"])
        await db.commit()

    snap = await _get_snapshot(base)
    assert snap is not None
    assert snap.merge_pending is True
    assert snap.summary_status == "pending"
    assert snap.summary_attempts == 0
    assert snap.summary is None

    # 模拟失败累计与 skipped 状态
    async with async_session_factory() as db:
        row = await db.get(KpLearningSnapshot, snap.id)
        row.summary_attempts = 3
        row.summary_status = "skipped"
        await db.commit()

        await kp_snapshot.mark_snapshot_dirty(db, base["user_id"], base["kp_id"])
        await db.commit()

    snap = await _get_snapshot(base)
    assert snap.merge_pending is True
    assert snap.summary_status == "pending"  # skipped 翻回
    assert snap.summary_attempts == 0  # 重试预算刷新

    # ready 状态标脏时保持 ready (滚动文档, 认领不看 status 只看脏标)
    async with async_session_factory() as db:
        row = await db.get(KpLearningSnapshot, snap.id)
        row.summary_status = "ready"
        await db.commit()
        await kp_snapshot.mark_snapshot_dirty(db, base["user_id"], base["kp_id"])
        await db.commit()
    snap = await _get_snapshot(base)
    assert snap.summary_status == "ready"
    assert snap.merge_pending is True


@pytest.mark.asyncio
async def test_mark_dirty_for_session_distinct_kps(base):
    """会话级标脏: 覆盖会话内全部知识点 (去重), 不遗漏当前未 flush 之外的记录。"""
    async with async_session_factory() as db:
        kp2 = KnowledgePoint(
            id=uuid4(), outline_id=base["outline_id"], title="第二知识点", chapter_index=1, order_index=2
        )
        db.add(kp2)
        await db.flush()
        q2 = Question(
            id=uuid4(),
            outline_id=base["outline_id"],
            kp_id=kp2.id,
            content_json={"stem": "第二题?", "correct_answer": "A"},
            standard_answer="A",
        )
        db.add(q2)
        await db.flush()
        for qid, answer in ((base["question_id"], "A"), (q2.id, "B"), (base["question_id"], "C")):
            db.add(
                Response(
                    id=uuid4(),
                    question_id=qid,
                    session_id=base["session_id"],
                    user_answer=answer,
                    final_verdict="ai_incorrect",
                    answered_at=now(),
                )
            )
        await db.commit()
        session = await db.get(Session, base["session_id"])
        await kp_snapshot.mark_snapshot_dirty_for_session(db, session)
        await db.commit()
        kp2_id = kp2.id

    async with async_session_factory() as db:
        rows = (
            (await db.execute(select(KpLearningSnapshot.kp_id).where(KpLearningSnapshot.user_id == base["user_id"])))
            .scalars()
            .all()
        )
    assert set(rows) == {base["kp_id"], kp2_id}


# ---------------------------------------------------------------------------
# prompt 注入块
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_build_block_empty_and_ready(base):
    """无行/未 ready/空白 -> 空串; ready -> 自带首部换行的数据标签块。"""
    async with async_session_factory() as db:
        assert await kp_snapshot.build_kp_snapshot_block(db, base["user_id"], base["kp_id"]) == ""

    async with async_session_factory() as db:
        db.add(
            KpLearningSnapshot(
                id=uuid4(), user_id=base["user_id"], kp_id=base["kp_id"], summary="生成中", summary_status="generating"
            )
        )
        await db.commit()
        assert await kp_snapshot.build_kp_snapshot_block(db, base["user_id"], base["kp_id"]) == ""

    async with async_session_factory() as db:
        snap = (
            await db.execute(select(KpLearningSnapshot).where(KpLearningSnapshot.user_id == base["user_id"]))
        ).scalar_one()
        snap.summary_status = "ready"
        snap.summary = _FAKE_MERGED
        await db.commit()
        block = await kp_snapshot.build_kp_snapshot_block(db, base["user_id"], base["kp_id"])

    assert block.startswith("\n## Learner Snapshot on This Knowledge Point")
    assert "<kp_learning_snapshot>" in block
    assert "薄弱点与误区: 计息基数" in block
    assert block.endswith("</kp_learning_snapshot>\n")

    # 超长截断
    async with async_session_factory() as db:
        snap = (
            await db.execute(select(KpLearningSnapshot).where(KpLearningSnapshot.user_id == base["user_id"]))
        ).scalar_one()
        snap.summary = "长" * 2000
        await db.commit()
        block = await kp_snapshot.build_kp_snapshot_block(db, base["user_id"], base["kp_id"])
    assert "..." in block
    assert len(block) < 1600


# ---------------------------------------------------------------------------
# 合并主流程
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_merge_happy_path(base, monkeypatch):
    """旧快照 + 答题/语音摘要材料 -> 合并落库, 水位线推进, 脏标清除。"""
    prompts = _patch_merge_ai(monkeypatch)
    answered = now() - timedelta(hours=2)
    vc_ts = now() - timedelta(hours=1)
    await _add_response(base, "答案甲", answered)
    await _add_ready_voice_chat(base, "语音里讨论了单利与复利差异。", vc_ts)

    async with async_session_factory() as db:
        await kp_snapshot.mark_snapshot_dirty(db, base["user_id"], base["kp_id"])
        await db.commit()
        snap = (
            await db.execute(select(KpLearningSnapshot).where(KpLearningSnapshot.user_id == base["user_id"]))
        ).scalar_one()
        snap.summary = "旧快照: 用户刚接触复利。"
        snap.summary_status = "ready"
        await db.commit()

    done = await _run_merges()
    assert done == 1

    snap = await _get_snapshot(base)
    assert snap.summary_status == "ready"
    assert snap.summary == _FAKE_MERGED
    assert snap.merge_pending is False
    assert snap.merged_response_until == answered
    assert snap.merged_voice_chat_until == vc_ts
    assert snap.merged_lesson_until is None  # 无课堂材料, 水位线不动
    assert snap.merged_dispute_until is None

    assert len(prompts) == 1
    prompt = prompts[0]
    assert "旧快照: 用户刚接触复利。" in prompt
    assert "答案甲" in prompt
    assert "语音里讨论了单利与复利差异。" in prompt
    assert "快照知识点" in prompt


@pytest.mark.asyncio
async def test_merge_backlog_truncation_continues_next_round(base, monkeypatch):
    """条数上限截断: 水位线只推进到最后准入项, 脏标保持, 下一轮续合并剩余材料。"""
    prompts = _patch_merge_ai(monkeypatch)
    monkeypatch.setattr(kp_snapshot, "_MAX_RESPONSE_ITEMS", 2)
    t1 = now() - timedelta(hours=3)
    t2 = now() - timedelta(hours=2)
    t3 = now() - timedelta(hours=1)
    await _add_response(base, "答案一", t1)
    await _add_response(base, "答案二", t2)
    await _add_response(base, "答案三", t3)

    async with async_session_factory() as db:
        await kp_snapshot.mark_snapshot_dirty(db, base["user_id"], base["kp_id"])
        await db.commit()

    await _run_merges()
    snap = await _get_snapshot(base)
    assert snap.merged_response_until == t2  # 只准入前两条
    assert snap.merge_pending is True  # 积压待续
    assert "答案一" in prompts[0]
    assert "答案二" in prompts[0]
    assert "答案三" not in prompts[0]

    await _run_merges()
    snap = await _get_snapshot(base)
    assert snap.merged_response_until == t3
    assert snap.merge_pending is False
    assert len(prompts) == 2
    assert "答案三" in prompts[1]
    assert "答案一" not in prompts[1]  # 水位线之前的不再重复进入材料
    assert _FAKE_MERGED in prompts[1]  # 上一轮快照作为 previous_snapshot


@pytest.mark.asyncio
async def test_merge_failure_then_retry(base, monkeypatch):
    """合并失败 -> failed + 脏标保持; 下一轮重试成功。"""
    _patch_merge_ai(monkeypatch, fail_times=1)
    await _add_response(base, "答案甲", now() - timedelta(hours=1))
    async with async_session_factory() as db:
        await kp_snapshot.mark_snapshot_dirty(db, base["user_id"], base["kp_id"])
        await db.commit()

    await _run_merges()
    snap = await _get_snapshot(base)
    assert snap.summary_status == "failed"
    assert snap.merge_pending is True
    assert snap.summary_attempts == 1

    await _run_merges()
    snap = await _get_snapshot(base)
    assert snap.summary_status == "ready"
    assert snap.summary == _FAKE_MERGED
    assert snap.summary_attempts == 2


@pytest.mark.asyncio
async def test_attempts_cap_blocks_until_dirty_reset(base, monkeypatch):
    """尝试达上限后不再认领; 新沉淀标脏重置预算后恢复。"""
    prompts = _patch_merge_ai(monkeypatch)
    await _add_response(base, "答案甲", now() - timedelta(hours=1))
    async with async_session_factory() as db:
        await kp_snapshot.mark_snapshot_dirty(db, base["user_id"], base["kp_id"])
        await db.commit()
        snap = (
            await db.execute(select(KpLearningSnapshot).where(KpLearningSnapshot.user_id == base["user_id"]))
        ).scalar_one()
        snap.summary_status = "failed"
        snap.summary_attempts = 3
        await db.commit()

    await _run_merges()
    assert prompts == []  # 未认领

    async with async_session_factory() as db:
        await kp_snapshot.mark_snapshot_dirty(db, base["user_id"], base["kp_id"])
        await db.commit()
    await _run_merges()
    assert len(prompts) == 1
    snap = await _get_snapshot(base)
    assert snap.summary_status == "ready"


@pytest.mark.asyncio
async def test_no_material_skipped_or_kept_ready(base, monkeypatch):
    """脏标但无新材料: 无既有摘要 -> skipped; 有既有摘要 -> 保持 ready; 均不调 AI。"""
    prompts = _patch_merge_ai(monkeypatch)
    future = now() + timedelta(days=1)
    async with async_session_factory() as db:
        db.add(
            KpLearningSnapshot(
                id=uuid4(),
                user_id=base["user_id"],
                kp_id=base["kp_id"],
                merge_pending=True,
                summary_status="pending",
                merged_response_until=future,
                merged_voice_chat_until=future,
                merged_lesson_until=future,
                merged_dispute_until=future,
            )
        )
        await db.commit()

    await _run_merges()
    snap = await _get_snapshot(base)
    assert snap.summary_status == "skipped"
    assert prompts == []

    # 有既有摘要时恢复 ready 而非 skipped
    async with async_session_factory() as db:
        snap_row = await db.get(KpLearningSnapshot, snap.id)
        snap_row.summary = "既有快照"
        snap_row.summary_status = "ready"
        snap_row.merge_pending = True
        await db.commit()
    await _run_merges()
    snap = await _get_snapshot(base)
    assert snap.summary_status == "ready"
    assert snap.summary == "既有快照"
    assert prompts == []


@pytest.mark.asyncio
async def test_orphan_scan_creates_and_merges(base, monkeypatch):
    """有单项摘要沉淀但无快照行 -> 孤儿补建并在同轮完成首次合并。"""
    prompts = _patch_merge_ai(monkeypatch)
    await _add_ready_voice_chat(base, "语音讨论了复利。", now() - timedelta(hours=1))

    await _run_merges()

    snap = await _get_snapshot(base)
    assert snap is not None
    assert snap.summary_status == "ready"
    assert snap.summary == _FAKE_MERGED
    assert snap.merged_voice_chat_until is not None
    assert len(prompts) == 1
    assert "首次生成" in prompts[0]
    assert "语音讨论了复利。" in prompts[0]


@pytest.mark.asyncio
async def test_sweep_stale_generating(base, monkeypatch):
    """generating 卡死超过阈值 -> 清扫重置 pending+脏标; attempts 达上限时不重认领。"""
    prompts = _patch_merge_ai(monkeypatch)
    async with async_session_factory() as db:
        db.add(
            KpLearningSnapshot(
                id=uuid4(),
                user_id=base["user_id"],
                kp_id=base["kp_id"],
                summary_status="generating",
                summary_attempts=3,
                merge_pending=False,
                updated_at=now() - timedelta(minutes=30),
            )
        )
        await db.commit()

    await _run_merges()

    snap = await _get_snapshot(base)
    assert snap.summary_status == "pending"
    assert snap.merge_pending is True
    assert prompts == []  # attempts 达上限, 本轮不认领


@pytest.mark.asyncio
async def test_dirty_during_generation_deferred_to_next_round(base, monkeypatch):
    """AI 调用期间新沉淀标脏 -> 写回后脏标保留, 下一轮增量合并。"""
    prompts: list[str] = []
    first_call = {"done": False}

    async def fake_call(db, user_id, function_point, messages, **kwargs):
        prompts.append(messages[0]["content"])
        if not first_call["done"]:
            first_call["done"] = True
            # 模拟合并期间另一事务标脏 (会话结束事件)
            await kp_snapshot.mark_snapshot_dirty(db, user_id, base["kp_id"])
            await db.commit()
        return KpSnapshotMergeAIResponse(snapshot=_FAKE_MERGED)

    monkeypatch.setattr(kp_snapshot, "resolve_and_call_ai_json", fake_call)
    await _add_response(base, "答案甲", now() - timedelta(hours=2))
    async with async_session_factory() as db:
        await kp_snapshot.mark_snapshot_dirty(db, base["user_id"], base["kp_id"])
        await db.commit()

    await _run_merges()
    snap = await _get_snapshot(base)
    assert snap.summary_status == "ready"
    assert snap.merge_pending is True  # 期间新到的脏标被保留

    # 下一轮: 新答题材料增量合并
    await _add_response(base, "答案乙", now() - timedelta(minutes=30))
    await _run_merges()
    snap = await _get_snapshot(base)
    assert snap.merge_pending is False
    assert len(prompts) == 2
    assert "答案乙" in prompts[1]
    assert _FAKE_MERGED in prompts[1]  # 上一轮结果作为旧快照


# ---------------------------------------------------------------------------
# 出题要求滚动列表 (question_requirements)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_merge_stores_question_requirements(base, monkeypatch):
    """合并输出的出题要求 normalize 后落库; 首次合并 prompt 渲染空占位。"""
    prompts = _patch_merge_ai(monkeypatch, requirements=["多出计算题", "  多出计算题 ", "题干用零售场景", 42])
    await _add_response(base, "答案甲", now() - timedelta(hours=1))
    async with async_session_factory() as db:
        await kp_snapshot.mark_snapshot_dirty(db, base["user_id"], base["kp_id"])
        await db.commit()

    await _run_merges()

    snap = await _get_snapshot(base)
    assert snap.summary_status == "ready"
    # normalize: 压缩空白 -> 去重 -> 丢非字符串
    assert snap.question_requirements == ["多出计算题", "题干用零售场景"]
    assert "(暂无已记录的要求)" in prompts[0]


@pytest.mark.asyncio
async def test_merge_renders_previous_requirements_and_keeps_on_none(base, monkeypatch):
    """已有滚动列表: prompt 渲染上一版; 合并输出字段缺失 (None) 时旧值保留 (失败解耦)。"""
    prompts = _patch_merge_ai(monkeypatch)  # requirements 默认 None
    await _add_response(base, "答案甲", now() - timedelta(hours=1))
    async with async_session_factory() as db:
        await kp_snapshot.mark_snapshot_dirty(db, base["user_id"], base["kp_id"])
        await db.commit()
        snap = (
            await db.execute(select(KpLearningSnapshot).where(KpLearningSnapshot.user_id == base["user_id"]))
        ).scalar_one()
        snap.summary = "旧快照"
        snap.summary_status = "ready"
        snap.question_requirements = ["多出计算题"]
        await db.commit()

    await _run_merges()

    snap = await _get_snapshot(base)
    assert snap.summary == _FAKE_MERGED  # 快照正文正常更新
    assert snap.question_requirements == ["多出计算题"]  # None -> 保留旧值
    assert "## Previous Question Requirements" in prompts[0]
    assert "- 多出计算题" in prompts[0]
    assert "(暂无已记录的要求)" not in prompts[0]


@pytest.mark.asyncio
async def test_build_requirements_block_gating(base):
    """注入块门控: 仅 ready 且要求非空时渲染; 无行 / NULL / failed 一律空串。"""
    from app.services.question_requirements import build_question_requirements_block

    async with async_session_factory() as db:
        # 无快照行
        assert await build_question_requirements_block(db, base["user_id"], base["kp_id"]) == ""

        db.add(
            KpLearningSnapshot(
                id=uuid4(),
                user_id=base["user_id"],
                kp_id=base["kp_id"],
                summary_status="ready",
                summary="旧快照",
                question_requirements=None,
            )
        )
        await db.commit()
        # ready 但无要求
        assert await build_question_requirements_block(db, base["user_id"], base["kp_id"]) == ""

        snap = (
            await db.execute(
                select(KpLearningSnapshot).where(
                    KpLearningSnapshot.user_id == base["user_id"], KpLearningSnapshot.kp_id == base["kp_id"]
                )
            )
        ).scalar_one()
        snap.question_requirements = ["多出计算题"]
        await db.commit()
        block = await build_question_requirements_block(db, base["user_id"], base["kp_id"])
        assert "<question_requirements>" in block
        assert "- 多出计算题" in block

        snap.summary_status = "failed"
        await db.commit()
        # 非 ready 不注入 (与快照正文 build_kp_snapshot_block 门控口径一致)
        assert await build_question_requirements_block(db, base["user_id"], base["kp_id"]) == ""


# ---------------------------------------------------------------------------
# 来源五: 卡片对话滚动 digest
# ---------------------------------------------------------------------------


async def _add_ready_card_chat(base: dict, digest: str, generated_at) -> None:
    async with async_session_factory() as db:
        conv = CardChatConversation(
            id=uuid4(),
            kp_id=base["kp_id"],
            user_id=base["user_id"],
            summary_status="ready",
            summary=digest,
            summary_generated_at=generated_at,
            summary_upto_seq=4,
            next_seq=5,
        )
        db.add(conv)
        await db.commit()


@pytest.mark.asyncio
async def test_merge_includes_card_chat_digest_and_watermark(base, monkeypatch):
    """材料五渲染进合并 prompt; 水位线推进; 重摘要刷新后自然重入覆盖。"""
    prompts = _patch_merge_ai(monkeypatch)
    ts = now() - timedelta(hours=1)
    await _add_ready_card_chat(base, "用户问了空安全, 澄清了非空变量必须初始化。", ts)

    async with async_session_factory() as db:
        await kp_snapshot.mark_snapshot_dirty(db, base["user_id"], base["kp_id"])
        await db.commit()

    assert await _run_merges() == 1
    snap = await _get_snapshot(base)
    assert snap.merged_card_chat_until == ts
    assert "新材料五" in prompts[0]
    assert "用户问了空安全, 澄清了非空变量必须初始化。" in prompts[0]

    # 重摘要 (summary_generated_at 刷新) → 自然重入, 新版本覆盖
    ts2 = now()
    async with async_session_factory() as db:
        conv = (
            await db.execute(select(CardChatConversation).where(CardChatConversation.user_id == base["user_id"]))
        ).scalar_one()
        conv.summary = "更新版: 用户已理解初始化规则, 仍疑惑 late 关键字。"
        conv.summary_generated_at = ts2
        await db.commit()
        await kp_snapshot.mark_snapshot_dirty(db, base["user_id"], base["kp_id"])
        await db.commit()

    assert await _run_merges() == 1
    snap = await _get_snapshot(base)
    assert snap.merged_card_chat_until == ts2
    assert "更新版: 用户已理解初始化规则" in prompts[1]


@pytest.mark.asyncio
async def test_orphan_scan_includes_card_chat_only_pair(base, monkeypatch):
    """仅有卡片对话沉淀 (无其他摘要源) 的 (user, kp) 也被孤儿补建覆盖。"""
    prompts = _patch_merge_ai(monkeypatch)
    await _add_ready_card_chat(base, "对话沉淀: 用户混淆了 final 与 const。", now() - timedelta(hours=1))

    await _run_merges()

    snap = await _get_snapshot(base)
    assert snap is not None
    assert snap.summary_status == "ready"
    assert snap.merged_card_chat_until is not None
    assert "对话沉淀: 用户混淆了 final 与 const。" in prompts[0]
