"""内容摘要定时任务测试 (对答如流对话摘要 / 轻松一课内容摘要 / 问一问对话摘要 / 知识点快照)。

monkeypatch `content_summary.resolve_and_call_ai_text` (语音/课堂摘要)、
`content_summary.resolve_and_call_ai_json` (问一问摘要+出题要求提取) 与
`kp_snapshot.resolve_and_call_ai_json` (快照合并+要求整合) 返回固定产物,
专注验证调度口径: 认领 -> 生成 -> ready / failed 重试 / skipped /
尝试上限 / 卡死清扫 / 批量上限 / 问一问空闲门槛与竞态复核 / ready 后快照标脏与同轮合并 /
出题要求的提取落库、材料渲染与失败解耦 (None 保留旧值)。

约定: 纯 async; 每个测试前清理数据, 测试后释放连接池 (asyncpg 约定)。
"""

from datetime import date, timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
from app.core.clock import now
from app.core.database import async_session_factory, engine
from app.models.dispute import Dispute
from app.models.easy_lesson import EasyLesson
from app.models.knowledge_point import KnowledgePoint
from app.models.kp_snapshot import KpLearningSnapshot
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.question import Question
from app.models.response import Response
from app.models.session import Session
from app.models.user import User
from app.models.voice_chat import VoiceChatMessage, VoiceChatSession
from app.schemas.ai_response import DisputeSummaryAIResponse, KpSnapshotMergeAIResponse
from app.services import content_summary, kp_snapshot
from sqlalchemy import delete, select, update

_TEST_USERNAME = "content_summary_test_user"

_FAKE_SNAPSHOT = "掌握趋势: 平稳\n薄弱点与误区: 计息基数\n已覆盖内容: 语音与追问\n未解决疑惑: 暂无"


async def _purge_users(usernames: list[str]) -> None:
    async with async_session_factory() as db:
        for username in usernames:
            user_result = await db.execute(select(User).where(User.username == username))
            user = user_result.scalar_one_or_none()
            if user is not None:
                await db.execute(
                    delete(Dispute).where(
                        Dispute.response_id.in_(
                            select(Response.id).where(
                                Response.session_id.in_(select(Session.id).where(Session.user_id == user.id))
                            )
                        )
                    )
                )
                session_ids = select(Session.id).where(Session.user_id == user.id)
                await db.execute(delete(Response).where(Response.session_id.in_(session_ids)))
                await db.execute(delete(Session).where(Session.user_id == user.id))
                outline_ids = select(Outline.id).where(Outline.user_id == user.id)
                await db.execute(delete(Question).where(Question.outline_id.in_(outline_ids)))
                await db.execute(delete(Plan).where(Plan.user_id == user.id))
                vc_ids = select(VoiceChatSession.id).where(VoiceChatSession.user_id == user.id)
                await db.execute(delete(VoiceChatMessage).where(VoiceChatMessage.session_id.in_(vc_ids)))
                await db.execute(delete(VoiceChatSession).where(VoiceChatSession.user_id == user.id))
                await db.execute(delete(EasyLesson).where(EasyLesson.user_id == user.id))
                await db.execute(delete(KpLearningSnapshot).where(KpLearningSnapshot.user_id == user.id))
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
    """创建测试用户 + 大纲 + 知识点 + 已结束语音会话(带消息) + 已就绪课堂(带文稿)
    + 答题链 (计划/会话/题目/答题记录) 与两条问一问对话 (仅问候 / 有实质追问)。

    问一问对话的 updated_at 保持"新鲜" (默认不满足空闲门槛), 需要认领的测试
    自行将其老化 (updated_at 是 DB onupdate 时钟, 不受测试时钟影响, 必须显式设置)。
    """
    async with async_session_factory() as db:
        user = User(password_hash="disabled-test-account", id=uuid4(), username=_TEST_USERNAME, nickname="摘要测试")
        db.add(user)
        await db.flush()
        outline = Outline(id=uuid4(), user_id=user.id, domain="摘要测试领域")
        db.add(outline)
        await db.flush()
        kp = KnowledgePoint(
            id=uuid4(), outline_id=outline.id, title="摘要知识点", description="描述", chapter_index=1, order_index=1
        )
        db.add(kp)
        await db.flush()

        chat = VoiceChatSession(
            id=uuid4(),
            user_id=user.id,
            outline_id=outline.id,
            kp_id=kp.id,
            style="buddy",
            status="ended",
            turn_count=2,
            ended_at=now(),
        )
        db.add(chat)
        await db.flush()
        db.add(VoiceChatMessage(session_id=chat.id, turn_index=1, role="user", content="什么是复利?"))
        db.add(VoiceChatMessage(session_id=chat.id, turn_index=1, role="assistant", content="复利就是利滚利。"))
        db.add(VoiceChatMessage(session_id=chat.id, turn_index=2, role="user", content="那单利呢?"))
        db.add(VoiceChatMessage(session_id=chat.id, turn_index=2, role="assistant", content="单利只按本金算。"))

        lesson = EasyLesson(
            id=uuid4(),
            user_id=user.id,
            outline_id=outline.id,
            kp_id=kp.id,
            status="ready",
            script_text="欢迎来到轻松一课。今天我们讲复利……",
            word_count=18,
            duration_seconds=60,
            lesson_date=date.today(),
            listened_at=now(),  # 已听完: 满足摘要闸门 (listened_at 非空)
        )
        db.add(lesson)

        # 答题链: 计划 -> 会话 -> 题目 -> 答题记录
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
            completed_count=1,
            current_index=1,
        )
        db.add(session)
        await db.flush()
        question = Question(
            id=uuid4(),
            outline_id=outline.id,
            kp_id=kp.id,
            content_json={
                "stem": "复利的计息基数是什么?",
                "options": [
                    {"label": "A", "text": "仅本金"},
                    {"label": "B", "text": "本金加已产生利息"},
                ],
                "correct_answer": "B",
            },
            standard_answer="B",
        )
        db.add(question)
        await db.flush()
        response = Response(
            id=uuid4(),
            question_id=question.id,
            session_id=session.id,
            user_answer="A",
            ai_grading_json={"correct": False},
            final_verdict="ai_incorrect",
            answered_at=now(),
        )
        db.add(response)
        await db.flush()

        # 问一问: 一条仅问候语 (无实质追问 -> skipped), 一条有用户追问
        ts = now().isoformat()
        dispute_greeting_only = Dispute(
            id=uuid4(),
            response_id=response.id,
            dialogue_json=[{"role": "ai", "content": "你好! 有什么想问的吗?", "timestamp": ts}],
        )
        dispute_real = Dispute(
            id=uuid4(),
            response_id=response.id,
            dialogue_json=[
                {"role": "ai", "content": "你好! 有什么想问的吗?", "timestamp": ts},
                {"role": "user", "content": "为什么不是A?", "timestamp": ts},
                {"role": "ai", "content": "因为复利每期把利息计入本金。", "timestamp": ts},
            ],
        )
        db.add_all([dispute_greeting_only, dispute_real])
        await db.commit()
        return {
            "user_id": user.id,
            "outline_id": outline.id,
            "kp_id": kp.id,
            "chat_id": chat.id,
            "lesson_id": lesson.id,
            "plan_id": plan.id,
            "session_id": session.id,
            "question_id": question.id,
            "response_id": response.id,
            "dispute_greeting_only_id": dispute_greeting_only.id,
            "dispute_real_id": dispute_real.id,
        }


def _patch_ai(monkeypatch, *, fail_points: set[str] | None = None):
    """monkeypatch AI 调用 (content_summary 与 kp_snapshot 两处): 默认按功能点返回
    固定摘要, fail_points 中的功能点抛异常。

    语音/课堂摘要走 text 通道; 问一问摘要与快照合并走 JSON 通道 (返回 schema
    实例, question_requirements 默认 None = 未提取/未整合, 旧值保留)。
    """
    calls: list[dict] = []
    fail_points = fail_points or set()

    def _guard(function_point: str, messages, user_id) -> None:
        calls.append({"function_point": function_point, "messages": messages, "user_id": user_id})
        if function_point in fail_points:
            raise RuntimeError("模拟 AI 故障")

    async def fake_text_call(db, user_id, function_point, messages, **kwargs):
        _guard(function_point, messages, user_id)
        if function_point == "voice_chat_summary":
            return "  用户与学伴讨论了复利与单利的区别。  "
        if function_point == "lesson_summary":
            return "  本课讲解了复利的概念与计算。  "
        raise AssertionError(f"意外的 text 功能点: {function_point}")

    async def fake_json_call(db, user_id, function_point, messages, **kwargs):
        _guard(function_point, messages, user_id)
        if function_point == "dispute_summary":
            return DisputeSummaryAIResponse(
                summary="  用户对计息基数存在疑惑, 已解释复利计入利息, 无未解决疑问。  ",
                question_requirements=None,
            )
        if function_point == "kp_snapshot_update":
            return KpSnapshotMergeAIResponse(snapshot=f"  {_FAKE_SNAPSHOT}  ", question_requirements=None)
        raise AssertionError(f"意外的 JSON 功能点: {function_point}")

    monkeypatch.setattr(content_summary, "resolve_and_call_ai_text", fake_text_call)
    monkeypatch.setattr(content_summary, "resolve_and_call_ai_json", fake_json_call)
    monkeypatch.setattr(kp_snapshot, "resolve_and_call_ai_json", fake_json_call)
    return calls


@pytest.mark.asyncio
async def test_tick_generates_both_summaries(seeded, monkeypatch):
    """一轮 tick: 语音会话与课堂摘要都生成并落库 (strip 后), 同轮快照被标脏并合并。"""
    calls = _patch_ai(monkeypatch)

    await content_summary.tick()

    async with async_session_factory() as db:
        chat = await db.get(VoiceChatSession, seeded["chat_id"])
        assert chat.summary_status == "ready"
        assert chat.summary == "用户与学伴讨论了复利与单利的区别。"
        assert chat.summary_generated_at is not None
        assert chat.summary_attempts == 1

        lesson = await db.get(EasyLesson, seeded["lesson_id"])
        assert lesson.summary_status == "ready"
        assert lesson.summary == "本课讲解了复利的概念与计算。"
        assert lesson.summary_generated_at is not None

        # 单项摘要 ready 后同事务标脏, 快照阶段同轮完成合并
        snap = (
            await db.execute(
                select(KpLearningSnapshot).where(
                    KpLearningSnapshot.user_id == seeded["user_id"], KpLearningSnapshot.kp_id == seeded["kp_id"]
                )
            )
        ).scalar_one()
        assert snap.summary_status == "ready"
        assert snap.summary == _FAKE_SNAPSHOT
        assert snap.merge_pending is False
        assert snap.merged_voice_chat_until is not None
        assert snap.merged_lesson_until is not None

    assert {c["function_point"] for c in calls} == {"voice_chat_summary", "lesson_summary", "kp_snapshot_update"}
    # prompt 里应带上对话原文 / 文稿原文
    vc_prompt = next(c["messages"][0]["content"] for c in calls if c["function_point"] == "voice_chat_summary")
    assert "什么是复利?" in vc_prompt
    assert "摘要知识点" in vc_prompt
    lesson_prompt = next(c["messages"][0]["content"] for c in calls if c["function_point"] == "lesson_summary")
    assert "今天我们讲复利" in lesson_prompt
    # 快照合并 prompt 里带上两条新单项摘要 (材料)
    snap_prompt = next(c["messages"][0]["content"] for c in calls if c["function_point"] == "kp_snapshot_update")
    assert "用户与学伴讨论了复利与单利的区别。" in snap_prompt
    assert "本课讲解了复利的概念与计算。" in snap_prompt
    assert "首次生成" in snap_prompt


@pytest.mark.asyncio
async def test_tick_ignores_unfinished_rows(seeded, monkeypatch):
    """active 会话与 preparing 课堂不在摘要口径内。"""
    calls = _patch_ai(monkeypatch)
    async with async_session_factory() as db:
        await db.execute(
            update(VoiceChatSession).where(VoiceChatSession.id == seeded["chat_id"]).values(status="active")
        )
        await db.execute(update(EasyLesson).where(EasyLesson.id == seeded["lesson_id"]).values(status="preparing"))
        await db.commit()

    await content_summary.tick()

    assert calls == []
    async with async_session_factory() as db:
        chat = await db.get(VoiceChatSession, seeded["chat_id"])
        lesson = await db.get(EasyLesson, seeded["lesson_id"])
        assert chat.summary_status == "pending"
        assert lesson.summary_status == "pending"


@pytest.mark.asyncio
async def test_unlistened_ready_lesson_not_summarized(seeded, monkeypatch):
    """摘要闸门: ready 但未听完 (listened_at 为空) 的课堂不生成摘要。"""
    calls = _patch_ai(monkeypatch)
    async with async_session_factory() as db:
        await db.execute(update(EasyLesson).where(EasyLesson.id == seeded["lesson_id"]).values(listened_at=None))
        await db.commit()

    await content_summary.tick()

    # 语音会话摘要照常, 课堂摘要被闸门拦下
    assert all(c["function_point"] != "lesson_summary" for c in calls)
    async with async_session_factory() as db:
        lesson = await db.get(EasyLesson, seeded["lesson_id"])
        assert lesson.summary_status == "pending"
        assert lesson.summary is None

    # 用户听完后 (listened_at 写入), 下一轮 tick 即生成
    async with async_session_factory() as db:
        await db.execute(update(EasyLesson).where(EasyLesson.id == seeded["lesson_id"]).values(listened_at=now()))
        await db.commit()
    await content_summary.tick()
    async with async_session_factory() as db:
        lesson = await db.get(EasyLesson, seeded["lesson_id"])
        assert lesson.summary_status == "ready"
        assert lesson.summary == "本课讲解了复利的概念与计算。"


@pytest.mark.asyncio
async def test_failure_marks_failed_then_retries_next_tick(seeded, monkeypatch):
    """AI 故障 -> failed(attempts=1); 下一轮恢复后重试成功 -> ready(attempts=2)。"""
    _patch_ai(monkeypatch, fail_points={"voice_chat_summary", "lesson_summary"})
    await content_summary.tick()

    async with async_session_factory() as db:
        chat = await db.get(VoiceChatSession, seeded["chat_id"])
        lesson = await db.get(EasyLesson, seeded["lesson_id"])
        assert chat.summary_status == "failed"
        assert chat.summary_attempts == 1
        assert lesson.summary_status == "failed"
        assert lesson.summary_attempts == 1

    _patch_ai(monkeypatch)
    await content_summary.tick()

    async with async_session_factory() as db:
        chat = await db.get(VoiceChatSession, seeded["chat_id"])
        lesson = await db.get(EasyLesson, seeded["lesson_id"])
        assert chat.summary_status == "ready"
        assert chat.summary_attempts == 2
        assert lesson.summary_status == "ready"
        assert lesson.summary_attempts == 2


@pytest.mark.asyncio
async def test_max_attempts_stops_retry(seeded, monkeypatch):
    """尝试次数达上限后不再认领 (避免无限重试烧钱)。"""
    calls = _patch_ai(monkeypatch)
    async with async_session_factory() as db:
        await db.execute(
            update(VoiceChatSession)
            .where(VoiceChatSession.id == seeded["chat_id"])
            .values(summary_status="failed", summary_attempts=3)
        )
        await db.execute(
            update(EasyLesson)
            .where(EasyLesson.id == seeded["lesson_id"])
            .values(summary_status="failed", summary_attempts=3)
        )
        await db.commit()

    await content_summary.tick()

    assert calls == []
    async with async_session_factory() as db:
        chat = await db.get(VoiceChatSession, seeded["chat_id"])
        assert chat.summary_status == "failed"
        assert chat.summary_attempts == 3


@pytest.mark.asyncio
async def test_empty_content_marked_skipped(seeded, monkeypatch):
    """无消息的已结束会话 / 无文稿的就绪课堂 -> skipped, 不调 AI。"""
    calls = _patch_ai(monkeypatch)
    async with async_session_factory() as db:
        await db.execute(delete(VoiceChatMessage).where(VoiceChatMessage.session_id == seeded["chat_id"]))
        await db.execute(update(EasyLesson).where(EasyLesson.id == seeded["lesson_id"]).values(script_text=None))
        await db.commit()

    await content_summary.tick()

    assert calls == []
    async with async_session_factory() as db:
        chat = await db.get(VoiceChatSession, seeded["chat_id"])
        lesson = await db.get(EasyLesson, seeded["lesson_id"])
        assert chat.summary_status == "skipped"
        assert lesson.summary_status == "skipped"


@pytest.mark.asyncio
async def test_stale_generating_reset_to_pending(seeded, monkeypatch):
    """generating 卡死超过阈值 -> 清扫阶段重置回 pending, 同轮重新生成。"""
    calls = _patch_ai(monkeypatch)
    async with async_session_factory() as db:
        await db.execute(
            update(VoiceChatSession)
            .where(VoiceChatSession.id == seeded["chat_id"])
            .values(summary_status="generating", updated_at=now() - timedelta(minutes=30))
        )
        await db.commit()

    await content_summary.tick()

    async with async_session_factory() as db:
        chat = await db.get(VoiceChatSession, seeded["chat_id"])
        assert chat.summary_status == "ready"
        assert chat.summary_attempts == 1
    assert any(c["function_point"] == "voice_chat_summary" for c in calls)


@pytest.mark.asyncio
async def test_processes_all_pending_summaries_per_tick(seeded, monkeypatch):
    """单轮处理全部待更新摘要，不按数量限流。"""
    calls = _patch_ai(monkeypatch)
    # 七个待更新会话应在同轮全部处理，不留下数量限制。
    async with async_session_factory() as db:
        for i in range(6):
            extra = VoiceChatSession(
                id=uuid4(),
                user_id=seeded["user_id"],
                outline_id=seeded["outline_id"],
                kp_id=seeded["kp_id"],
                status="ended",
                turn_count=1,
                ended_at=now() - timedelta(minutes=i + 1),
            )
            db.add(extra)
            await db.flush()
            db.add(VoiceChatMessage(session_id=extra.id, turn_index=1, role="user", content=f"问题{i}"))
            db.add(VoiceChatMessage(session_id=extra.id, turn_index=1, role="assistant", content=f"回答{i}"))
        await db.commit()

    await content_summary.tick()

    vc_calls = [c for c in calls if c["function_point"] == "voice_chat_summary"]
    assert len(vc_calls) == 7

    async with async_session_factory() as db:
        result = await db.execute(
            select(VoiceChatSession.summary_status).where(VoiceChatSession.user_id == seeded["user_id"])
        )
        statuses = [row[0] for row in result.all()]
        assert statuses.count("ready") == 7
        assert statuses.count("pending") == 0


# ---------------------------------------------------------------------------
# 问一问对话摘要 (空闲门槛 / skipped / 竞态复核 / 重生成)
# ---------------------------------------------------------------------------


async def _age_disputes(seeded: dict, minutes: int = 11) -> None:
    """把问一问对话的 updated_at 显式老化 (onupdate 用 DB 时钟, 不受测试时钟影响)。"""
    async with async_session_factory() as db:
        await db.execute(
            update(Dispute)
            .where(Dispute.response_id == seeded["response_id"])
            .values(updated_at=now() - timedelta(minutes=minutes))
        )
        await db.commit()


@pytest.mark.asyncio
async def test_dispute_idle_gate(seeded, monkeypatch):
    """空闲门槛: updated_at 新鲜的问一问对话不认领; 老化后下一轮生成。"""
    calls = _patch_ai(monkeypatch)

    await content_summary.tick()
    assert all(c["function_point"] != "dispute_summary" for c in calls)

    await _age_disputes(seeded)
    await content_summary.tick()

    async with async_session_factory() as db:
        dispute = await db.get(Dispute, seeded["dispute_real_id"])
        assert dispute.summary_status == "ready"
        assert dispute.summary == "用户对计息基数存在疑惑, 已解释复利计入利息, 无未解决疑问。"
        assert dispute.summary_generated_at is not None


@pytest.mark.asyncio
async def test_dispute_greeting_only_skipped(seeded, monkeypatch):
    """仅问候语 (无用户消息) 的问一问对话 -> skipped, 不调 AI。"""
    calls = _patch_ai(monkeypatch)
    await _age_disputes(seeded)

    await content_summary.tick()

    async with async_session_factory() as db:
        greeting_only = await db.get(Dispute, seeded["dispute_greeting_only_id"])
        assert greeting_only.summary_status == "skipped"
        assert greeting_only.summary is None
    # 只有实质追问那条调用了 AI
    dispute_calls = [c for c in calls if c["function_point"] == "dispute_summary"]
    assert len(dispute_calls) == 1


@pytest.mark.asyncio
async def test_dispute_summary_prompt_content(seeded, monkeypatch):
    """摘要 prompt 含知识点标题 / 题干 / 完整追问对话 (去问候语)。"""
    calls = _patch_ai(monkeypatch)
    await _age_disputes(seeded)

    await content_summary.tick()

    prompt = next(c["messages"][0]["content"] for c in calls if c["function_point"] == "dispute_summary")
    assert "摘要知识点" in prompt
    assert "复利的计息基数是什么?" in prompt
    assert "为什么不是A?" in prompt
    assert "因为复利每期把利息计入本金。" in prompt
    # 问候语被剥离
    assert "你好! 有什么想问的吗?" not in prompt


@pytest.mark.asyncio
async def test_mark_dispute_summary_stale_unit():
    """新用户消息使既有摘要过期: ready/skipped/failed 重置 pending, generating 不动。

    纯内存对象测试, 但保持 async 以遵守"DB 文件不混 sync 测试"的 asyncpg 约定。
    """
    from app.services.dispute import _mark_dispute_summary_stale

    for status in ("ready", "skipped", "failed"):
        d = Dispute(id=uuid4(), response_id=uuid4(), dialogue_json=[], summary_status=status, summary_attempts=2)
        _mark_dispute_summary_stale(d)
        assert d.summary_status == "pending"
        assert d.summary_attempts == 0

    d = Dispute(id=uuid4(), response_id=uuid4(), dialogue_json=[], summary_status="generating", summary_attempts=1)
    _mark_dispute_summary_stale(d)
    assert d.summary_status == "generating"
    assert d.summary_attempts == 1


@pytest.mark.asyncio
async def test_dispute_race_guard_mid_generation(seeded, monkeypatch):
    """生成期间对话有新消息 (updated_at 变化) -> 丢弃结果回 pending, 不写过期摘要。"""
    calls: list[dict] = []

    async def fake_text_call(db, user_id, function_point, messages, **kwargs):
        calls.append({"function_point": function_point})
        raise AssertionError(f"意外的 text 功能点: {function_point}")

    async def fake_json_call(db, user_id, function_point, messages, **kwargs):
        calls.append({"function_point": function_point})
        if function_point == "dispute_summary":
            # 模拟用户在 AI 调用期间继续追问 (触发 onupdate 刷新 updated_at)
            await db.execute(
                update(Dispute)
                .where(Dispute.id == seeded["dispute_real_id"])
                .values(
                    dialogue_json=[
                        {"role": "ai", "content": "你好!", "timestamp": "t0"},
                        {"role": "user", "content": "为什么不是A?", "timestamp": "t1"},
                        {"role": "ai", "content": "因为计息基数。", "timestamp": "t2"},
                        {"role": "user", "content": "那分期还款呢?", "timestamp": "t3"},
                    ]
                )
            )
            return DisputeSummaryAIResponse(summary="过期的摘要", question_requirements=["不该被写入的要求"])
        if function_point == "kp_snapshot_update":
            return KpSnapshotMergeAIResponse(snapshot=_FAKE_SNAPSHOT)
        raise AssertionError(f"意外的 JSON 功能点: {function_point}")

    monkeypatch.setattr(content_summary, "resolve_and_call_ai_text", fake_text_call)
    monkeypatch.setattr(content_summary, "resolve_and_call_ai_json", fake_json_call)
    monkeypatch.setattr(kp_snapshot, "resolve_and_call_ai_json", fake_json_call)
    await _age_disputes(seeded)

    await content_summary.tick()

    async with async_session_factory() as db:
        dispute = await db.get(Dispute, seeded["dispute_real_id"])
        assert dispute.summary_status == "pending"
        assert dispute.summary is None
        # 竞态丢弃的结果里附带的出题要求同样不落库
        assert dispute.question_requirements is None


@pytest.mark.asyncio
async def test_dispute_ready_marks_snapshot_dirty_and_merges(seeded, monkeypatch):
    """问一问摘要 ready 后同事务标脏快照, 同轮合并; 快照材料含追问摘要与题干。"""
    calls = _patch_ai(monkeypatch)
    await _age_disputes(seeded)

    await content_summary.tick()

    async with async_session_factory() as db:
        snap = (
            await db.execute(
                select(KpLearningSnapshot).where(
                    KpLearningSnapshot.user_id == seeded["user_id"], KpLearningSnapshot.kp_id == seeded["kp_id"]
                )
            )
        ).scalar_one()
        assert snap.summary_status == "ready"
        assert snap.merged_dispute_until is not None
        assert snap.merged_response_until is not None  # 答题记录一并作为材料
    snap_prompt = next(c["messages"][0]["content"] for c in calls if c["function_point"] == "kp_snapshot_update")
    assert "用户对计息基数存在疑惑" in snap_prompt
    assert "复利的计息基数是什么?" in snap_prompt
    assert "verdict=incorrect" in snap_prompt  # 答题记录结构化渲染


@pytest.mark.asyncio
async def test_dispute_regenerated_after_new_message(seeded, monkeypatch):
    """摘要生成后用户重入追问 -> 显式重置 pending -> 老化后重新生成, 快照再次合并。"""
    calls = _patch_ai(monkeypatch)
    await _age_disputes(seeded)
    await content_summary.tick()

    async with async_session_factory() as db:
        dispute = await db.get(Dispute, seeded["dispute_real_id"])
        assert dispute.summary_status == "ready"
        first_generated_at = dispute.summary_generated_at

        # 用户从答题历史重入, 追加新消息 (镜像 chat_dispute 的写入路径)
        from app.services.dispute import _mark_dispute_summary_stale

        dialogue = list(dispute.dialogue_json)
        dialogue.append({"role": "user", "content": "那按月计息呢?", "timestamp": now().isoformat()})
        dispute.dialogue_json = dialogue
        _mark_dispute_summary_stale(dispute)
        await db.commit()

    await _age_disputes(seeded)
    await content_summary.tick()

    async with async_session_factory() as db:
        dispute = await db.get(Dispute, seeded["dispute_real_id"])
        assert dispute.summary_status == "ready"
        assert dispute.summary_generated_at > first_generated_at
        assert dispute.summary_attempts == 1  # 重置后重新计数
        snap = (
            await db.execute(
                select(KpLearningSnapshot).where(
                    KpLearningSnapshot.user_id == seeded["user_id"], KpLearningSnapshot.kp_id == seeded["kp_id"]
                )
            )
        ).scalar_one()
        # 新版摘要超过快照水位线 -> 再次合并 (滚动更新)
        assert snap.merged_dispute_until >= dispute.summary_generated_at
    assert sum(1 for c in calls if c["function_point"] == "dispute_summary") == 2
    assert sum(1 for c in calls if c["function_point"] == "kp_snapshot_update") == 2


@pytest.mark.asyncio
async def test_dispute_requirements_extracted_and_merged_into_snapshot(seeded, monkeypatch):
    """问一问摘要同轮提取出题要求 -> normalize 后落 dispute 列; 快照合并材料
    渲染结构化要求行 (不依赖摘要文本), 上一版占位渲染; 合并输出写快照滚动列表。"""
    calls: list[dict] = []

    async def fake_text_call(db, user_id, function_point, messages, **kwargs):
        calls.append({"function_point": function_point, "messages": messages})
        if function_point == "voice_chat_summary":
            return "用户与学伴讨论了复利。"
        if function_point == "lesson_summary":
            return "本课讲解了复利。"
        raise AssertionError(f"意外的 text 功能点: {function_point}")

    async def fake_json_call(db, user_id, function_point, messages, **kwargs):
        calls.append({"function_point": function_point, "messages": messages})
        if function_point == "dispute_summary":
            return DisputeSummaryAIResponse(
                summary="用户对计息基数存在疑惑, 并要求以后多出计算题。",
                # 含重复项(压缩空白后)/非字符串 — normalize 应清理
                question_requirements=["多出计算题", "题干用零售业务场景", "  多出计算题  ", 42],
            )
        if function_point == "kp_snapshot_update":
            return KpSnapshotMergeAIResponse(
                snapshot=_FAKE_SNAPSHOT,
                question_requirements=["多出计算题", "题干用零售业务场景"],
            )
        raise AssertionError(f"意外的 JSON 功能点: {function_point}")

    monkeypatch.setattr(content_summary, "resolve_and_call_ai_text", fake_text_call)
    monkeypatch.setattr(content_summary, "resolve_and_call_ai_json", fake_json_call)
    monkeypatch.setattr(kp_snapshot, "resolve_and_call_ai_json", fake_json_call)
    await _age_disputes(seeded)

    await content_summary.tick()

    async with async_session_factory() as db:
        dispute = await db.get(Dispute, seeded["dispute_real_id"])
        assert dispute.summary_status == "ready"
        # normalize: 压缩空白 -> 去重 -> 丢非字符串
        assert dispute.question_requirements == ["多出计算题", "题干用零售业务场景"]
        snap = (
            await db.execute(
                select(KpLearningSnapshot).where(
                    KpLearningSnapshot.user_id == seeded["user_id"], KpLearningSnapshot.kp_id == seeded["kp_id"]
                )
            )
        ).scalar_one()
        assert snap.summary_status == "ready"
        assert snap.question_requirements == ["多出计算题", "题干用零售业务场景"]

    snap_prompt = next(c["messages"][0]["content"] for c in calls if c["function_point"] == "kp_snapshot_update")
    # 合并材料含结构化要求行 (与摘要文本独立)
    assert "用户提出的出题要求" in snap_prompt
    assert "多出计算题" in snap_prompt
    # 首次合并: 上一版要求列表为空 -> 占位渲染
    assert "(暂无已记录的要求)" in snap_prompt


@pytest.mark.asyncio
async def test_requirements_missing_field_keeps_previous(seeded, monkeypatch):
    """失败解耦: AI 未返回 question_requirements 字段 (None) 时, dispute 列与
    快照滚动列表都保留旧值不被清空; 重生成轮的合并 prompt 渲染上一版列表。"""
    first_round_reqs = ["多出计算题"]
    state = {"round": 1}

    async def fake_text_call(db, user_id, function_point, messages, **kwargs):
        if function_point == "voice_chat_summary":
            return "用户与学伴讨论了复利。"
        if function_point == "lesson_summary":
            return "本课讲解了复利。"
        raise AssertionError(f"意外的 text 功能点: {function_point}")

    async def fake_json_call(db, user_id, function_point, messages, **kwargs):
        if function_point == "dispute_summary":
            reqs = first_round_reqs if state["round"] == 1 else None
            return DisputeSummaryAIResponse(summary="用户对计息基数存在疑惑。", question_requirements=reqs)
        if function_point == "kp_snapshot_update":
            reqs = first_round_reqs if state["round"] == 1 else None
            return KpSnapshotMergeAIResponse(snapshot=_FAKE_SNAPSHOT, question_requirements=reqs)
        raise AssertionError(f"意外的 JSON 功能点: {function_point}")

    monkeypatch.setattr(content_summary, "resolve_and_call_ai_text", fake_text_call)
    monkeypatch.setattr(content_summary, "resolve_and_call_ai_json", fake_json_call)
    monkeypatch.setattr(kp_snapshot, "resolve_and_call_ai_json", fake_json_call)
    prompts: list[str] = []
    real_json_call = fake_json_call

    async def spy_json_call(db, user_id, function_point, messages, **kwargs):
        if function_point == "kp_snapshot_update":
            prompts.append(messages[0]["content"])
        return await real_json_call(db, user_id, function_point, messages, **kwargs)

    monkeypatch.setattr(kp_snapshot, "resolve_and_call_ai_json", spy_json_call)

    # 第一轮: 正常提取并整合
    await _age_disputes(seeded)
    await content_summary.tick()
    async with async_session_factory() as db:
        dispute = await db.get(Dispute, seeded["dispute_real_id"])
        assert dispute.question_requirements == first_round_reqs

    # 用户重入追问 -> stale 重置 -> 第二轮 AI 未返回字段 (None)
    state["round"] = 2
    async with async_session_factory() as db:
        from app.services.dispute import _mark_dispute_summary_stale

        dispute = await db.get(Dispute, seeded["dispute_real_id"])
        dialogue = list(dispute.dialogue_json)
        dialogue.append({"role": "user", "content": "那按月计息呢?", "timestamp": now().isoformat()})
        dispute.dialogue_json = dialogue
        _mark_dispute_summary_stale(dispute)
        await db.commit()

    await _age_disputes(seeded)
    await content_summary.tick()

    async with async_session_factory() as db:
        dispute = await db.get(Dispute, seeded["dispute_real_id"])
        assert dispute.summary_status == "ready"
        # None = 字段缺失 -> dispute 列保留旧值 (失败解耦)
        assert dispute.question_requirements == first_round_reqs
        snap = (
            await db.execute(
                select(KpLearningSnapshot).where(
                    KpLearningSnapshot.user_id == seeded["user_id"], KpLearningSnapshot.kp_id == seeded["kp_id"]
                )
            )
        ).scalar_one()
        # 合并输出 None -> 快照滚动列表同样保留
        assert snap.question_requirements == first_round_reqs
    # 第二轮合并 prompt 渲染了上一版要求列表
    assert any("## Previous Question Requirements" in p and "多出计算题" in p for p in prompts[1:])
