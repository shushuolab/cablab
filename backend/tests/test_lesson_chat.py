"""课程答疑 API、归属隔离、幂等、知识点归属和增量学习快照。"""

import json
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
from app.api.deps import get_current_user
from app.core.clock import now, today
from app.core.database import async_session_factory, engine
from app.core.security import get_password_hash
from app.main import app
from app.models.easy_lesson import EasyLesson
from app.models.knowledge_point import KnowledgePoint
from app.models.kp_snapshot import KpLearningSnapshot
from app.models.lesson_chat import LessonChatConversation, LessonChatMessage, LessonChatSummary
from app.models.outline import Outline
from app.models.user import User
from app.schemas.lesson_chat import LessonChatDigest, LessonChatDigestItem
from app.services import kp_snapshot, lesson_chat, lesson_chat_summary
from app.services.agent_runner import AgentResult
from app.services.ai_call import AIResponseError
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture(autouse=True)
async def dispose():
    yield
    await engine.dispose()


@pytest_asyncio.fixture
async def env(monkeypatch):
    async with async_session_factory() as db:
        user = User(
            username=f"lesson_chat_{uuid4().hex[:10]}",
            password_hash=get_password_hash("test-pass"),
            nickname="课程答疑测试",
        )
        db.add(user)
        await db.flush()
        outline = Outline(user_id=user.id, domain="统计学", depth_type="basic", chapters_json=[], status="active")
        db.add(outline)
        await db.flush()
        kps = [
            KnowledgePoint(outline_id=outline.id, chapter_index=0, title=title, description=title, order_index=i)
            for i, title in enumerate(["条件概率", "贝叶斯定理"])
        ]
        db.add_all(kps)
        await db.flush()
        lesson = EasyLesson(
            user_id=user.id,
            outline_id=outline.id,
            kp_id=kps[0].id,
            kp_ids=[str(kp.id) for kp in kps],
            lesson_date=today(),
            status="preparing",
            script_text="课程原文：概率的条件不同，所以不能直接互换。",
            timeline_json={
                "beats": [
                    {
                        "text": "条件不同",
                        "start": 0,
                        "end": 10,
                        "sentences": [{"text": "条件不同，所以不能互换。", "start": 2, "end": 10}],
                    }
                ]
            },
        )
        db.add(lesson)
        await db.commit()
        result = SimpleNamespace(user=user, lesson=lesson, kps=kps, captured=[], fail=False, ids=[str(kps[0].id)])

    async def current_user():
        return result.user

    app.dependency_overrides[get_current_user] = current_user

    async def resolve(**kwargs):
        return SimpleNamespace(client=None, model="test", user_profile_block="画像标记", enable_thinking=False)

    monkeypatch.setattr(lesson_chat, "resolve_ai_call", resolve)

    class Runner:
        def __init__(self, **kwargs):
            assert kwargs["user_profile_block"] == "画像标记"

        def register_tool(self, *args):
            pass

        async def run(self, **kwargs):
            result.captured.append(kwargs["messages"])
            if result.fail:
                raise AIResponseError("模拟 AI 故障")
            value = json.dumps({"response": "条件人群不同，需要区分。", "kp_ids": result.ids}, ensure_ascii=False)
            if all(kid in [str(kp.id) for kp in result.kps] for kid in result.ids):
                assert await kwargs["completion_check"](value) is None
            else:
                assert await kwargs["completion_check"](value)
            return AgentResult(final_text=value, iterations=1, total_tokens=10, completion_rounds=0)

    monkeypatch.setattr(lesson_chat, "AgentRunner", Runner)
    yield result
    app.dependency_overrides.pop(get_current_user, None)
    from app.services.account_service import delete_account

    async with async_session_factory() as db:
        user = await db.get(User, result.user.id)
        await delete_account(db, user)
        await db.commit()


@pytest_asyncio.fixture
async def client(env):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


def body(**kwargs):
    return {"message": "这里为什么不能互换？", "position_seconds": 4, "request_id": str(uuid4()), **kwargs}


async def post(client, env, **kwargs):
    return await client.post(f"/api/v1/easy-lessons/{env.lesson.id}/chat", json=body(**kwargs))


async def test_progressive_course_prompt_and_persistence(client, env):
    response = await post(client, env)
    assert response.status_code == 200, response.text
    data = response.json()
    assert len(data["messages"]) == 2
    assert data["messages"][0]["quote"] == "条件不同，所以不能互换。"
    system = env.captured[0][0]["content"]
    assert "课程原文" in system and "条件概率" in system and "贝叶斯定理" in system
    assert '"position_seconds": 4.0' in system
    current = json.loads(env.captured[0][-1]["content"])
    assert current["quote"] == data["messages"][0]["quote"]
    assert current["position_seconds"] == data["messages"][0]["position_seconds"]
    assert current["question"] == body()["message"]
    again = await client.get(f"/api/v1/easy-lessons/{env.lesson.id}/chat")
    assert again.json()["messages"] == data["messages"]


async def test_retry_idempotent_and_history_position(client, env):
    request = body()
    path = f"/api/v1/easy-lessons/{env.lesson.id}/chat"
    first = await client.post(path, json=request)
    second = await client.post(path, json=request)
    assert first.json() == second.json()
    assert len(env.captured) == 1
    await post(client, env, position_seconds=8, message="再解释一下")
    assert "position_seconds" in env.captured[-1][1]["content"]
    assert len(env.captured[-1]) == 4


async def test_latest_deictic_question_uses_its_own_playback_anchor(client, env):
    previous_quote = "先从data_lock_waits找到等待链，确定谁在等谁。"
    current_quote = "开启innodb_print_all_deadlocks，"
    current_passage = current_quote + "让每一次死锁都持久化到Error Log里，而不是只依赖一次性的状态输出。"
    async with async_session_factory() as db:
        await db.execute(
            update(EasyLesson)
            .where(EasyLesson.id == env.lesson.id)
            .values(
                timeline_json={
                    "beats": [
                        {
                            "text": previous_quote,
                            "start": 537.7,
                            "end": 541.615,
                            "sentences": [{"text": previous_quote, "start": 537.7, "end": 541.615}],
                        },
                        {
                            "text": current_passage,
                            "start": 838.272,
                            "end": 873.24,
                            "sentences": [{"text": current_quote, "start": 840.772, "end": 843.487}],
                        },
                    ]
                }
            )
        )
        await db.commit()

    assert (await post(client, env, message="你好啊", position_seconds=539.833164)).status_code == 200
    response = await post(client, env, message="这个呢", position_seconds=842.3, quote=previous_quote)
    assert response.status_code == 200, response.text
    messages = env.captured[-1]
    assert json.loads(messages[1]["content"])["quote"] == previous_quote
    current = json.loads(messages[-1]["content"])
    assert current == {
        "question": "这个呢",
        "position_seconds": 842.3,
        "quote": current_quote,
        "passage": current_passage,
        "attachment_ids": [],
    }
    saved = response.json()["messages"][-2]
    assert saved["quote"] == current["quote"]
    assert saved["position_seconds"] == current["position_seconds"]


async def test_failure_rolls_back_messages(client, env):
    env.fail = True
    response = await post(client, env)
    assert response.status_code == 502
    data = (await client.get(f"/api/v1/easy-lessons/{env.lesson.id}/chat")).json()
    assert data["messages"] == []


async def test_foreign_lesson_denied(client, env):
    async with async_session_factory() as db:
        other = User(username=f"other_{uuid4().hex[:10]}", password_hash="unused", nickname="其他用户")
        db.add(other)
        await db.flush()
        oid = other.id
        await db.execute(update(EasyLesson).where(EasyLesson.id == env.lesson.id).values(user_id=oid))
        await db.commit()
    try:
        assert (await post(client, env)).status_code == 404
        assert (await client.get(f"/api/v1/easy-lessons/{env.lesson.id}/chat")).status_code == 404
    finally:
        async with async_session_factory() as db:
            await db.execute(update(EasyLesson).where(EasyLesson.id == env.lesson.id).values(user_id=env.user.id))
            await db.delete(await db.get(User, oid))
            await db.commit()


@pytest.mark.parametrize("ids", ["unknown", "empty", "both"])
async def test_attribution_validation(client, env, ids):
    env.ids = [str(uuid4())] if ids == "unknown" else [] if ids == "empty" else [str(kp.id) for kp in env.kps]
    response = await post(client, env)
    assert response.status_code == (502 if ids == "unknown" else 200), response.text
    async with async_session_factory() as db:
        conv = await db.scalar(select(LessonChatConversation).where(LessonChatConversation.lesson_id == env.lesson.id))
        if ids == "unknown":
            assert conv is not None
            assert not list(
                await db.scalars(select(LessonChatMessage).where(LessonChatMessage.conversation_id == conv.id))
            )
        else:
            rows = list(
                (await db.scalars(select(LessonChatMessage).where(LessonChatMessage.conversation_id == conv.id))).all()
            )
            assert all(row.kp_ids == env.ids for row in rows)


async def test_empty_script_and_invalid_input(client, env):
    assert (await post(client, env, message="  ")).status_code == 422
    assert (await post(client, env, position_seconds=-1)).status_code == 422
    async with async_session_factory() as db:
        await db.execute(update(EasyLesson).where(EasyLesson.id == env.lesson.id).values(script_text=None))
        await db.commit()
    assert (await post(client, env)).status_code == 409


async def test_summary_only_updates_discussed_kp_and_snapshot_watermark(client, env, monkeypatch):
    await post(client, env)
    prompts = []

    async def fake_digest(**kwargs):
        prompts.append(kwargs["messages"][0]["content"])
        return LessonChatDigest(
            summaries=[
                LessonChatDigestItem(
                    kp_id=env.kps[0].id, summary="用户仍混淆条件概率的方向；AI已举例解释，尚无独立理解证据。"
                )
            ]
        )

    monkeypatch.setattr(lesson_chat_summary, "resolve_and_call_ai_json", fake_digest)
    async with async_session_factory() as db:
        assert await lesson_chat_summary.run_lesson_chat_summaries(db) == 0
        await db.execute(
            update(LessonChatConversation)
            .where(LessonChatConversation.lesson_id == env.lesson.id)
            .values(updated_at=now() - timedelta(minutes=30))
        )
        await db.commit()
        assert await lesson_chat_summary.run_lesson_chat_summaries(db) == 1
        summaries = list((await db.scalars(select(LessonChatSummary))).all())
        assert [s.kp_id for s in summaries if s.kp_id in [kp.id for kp in env.kps]] == [env.kps[0].id]
        snap = await db.scalar(
            select(KpLearningSnapshot).where(
                KpLearningSnapshot.user_id == env.user.id, KpLearningSnapshot.kp_id == env.kps[0].id
            )
        )
        assert snap.merge_pending
        text, watermarks, has_new, _ = await kp_snapshot._collect_material(db, snap)
        assert "仍混淆条件概率" in text and has_new
        snap.merged_lesson_chat_until = watermarks["merged_lesson_chat_until"]
        _, _, has_new, _ = await kp_snapshot._collect_material(db, snap)
        assert not has_new
        assert await lesson_chat_summary.run_lesson_chat_summaries(db) == 0
    assert "这里为什么不能互换" in prompts[0]


async def test_summary_wrong_attribution_rejected(client, env, monkeypatch):
    await post(client, env)

    async def wrong(**kwargs):
        return LessonChatDigest(summaries=[LessonChatDigestItem(kp_id=env.kps[1].id, summary="错误归属")])

    monkeypatch.setattr(lesson_chat_summary, "resolve_and_call_ai_json", wrong)
    async with async_session_factory() as db:
        await db.execute(
            update(LessonChatConversation)
            .where(LessonChatConversation.lesson_id == env.lesson.id)
            .values(updated_at=now() - timedelta(minutes=30))
        )
        await db.commit()
        await lesson_chat_summary.run_lesson_chat_summaries(db)
        conv = await db.scalar(select(LessonChatConversation).where(LessonChatConversation.lesson_id == env.lesson.id))
        assert conv.summary_status == "failed" and conv.summary_upto_seq == 0
        assert not await db.scalar(select(LessonChatSummary).where(LessonChatSummary.conversation_id == conv.id))


async def test_summary_discards_result_when_new_turn_arrives(client, env, monkeypatch):
    await post(client, env)
    raced = False

    async def delayed(**kwargs):
        nonlocal raced
        if not raced:
            raced = True
            async with async_session_factory() as other:
                conv = await other.scalar(
                    select(LessonChatConversation).where(LessonChatConversation.lesson_id == env.lesson.id)
                )
                other.add_all(
                    [
                        LessonChatMessage(
                            conversation_id=conv.id, seq=3, role="user", content="仍然不理解", kp_ids=env.ids
                        ),
                        LessonChatMessage(
                            conversation_id=conv.id, seq=4, role="ai", content="进一步解释", kp_ids=env.ids
                        ),
                    ]
                )
                conv.next_seq = 5
                conv.updated_at = now()
                await other.commit()
        return LessonChatDigest(summaries=[LessonChatDigestItem(kp_id=env.kps[0].id, summary="用户仍有困惑")])

    monkeypatch.setattr(lesson_chat_summary, "resolve_and_call_ai_json", delayed)
    async with async_session_factory() as db:
        await db.execute(
            update(LessonChatConversation)
            .where(LessonChatConversation.lesson_id == env.lesson.id)
            .values(updated_at=now() - timedelta(minutes=30))
        )
        await db.commit()
        assert await lesson_chat_summary.run_lesson_chat_summaries(db) == 0
        conv = await db.scalar(select(LessonChatConversation).where(LessonChatConversation.lesson_id == env.lesson.id))
        assert conv.summary_upto_seq == 0 and conv.summary_status == "pending"
        assert not await db.scalar(select(LessonChatSummary).where(LessonChatSummary.conversation_id == conv.id))
        conv.updated_at = now() - timedelta(minutes=30)
        await db.commit()
        assert await lesson_chat_summary.run_lesson_chat_summaries(db) == 1
        await db.refresh(conv)
        assert conv.summary_upto_seq == 4


async def test_new_turn_after_idempotent_retry(client, env):
    request = body()
    path = f"/api/v1/easy-lessons/{env.lesson.id}/chat"
    first = await client.post(path, json=request)
    assert first.status_code == 200
    assert (await client.post(path, json=request)).status_code == 200
    assert len(env.captured) == 1
    assert (await post(client, env)).status_code == 200
    assert len(env.captured) == 2


async def test_summary_incrementally_replaces_only_discussed_knowledge_point(client, env, monkeypatch):
    prompts = []
    target = env.kps[0].id

    async def digest(**kwargs):
        prompts.append(kwargs["messages"][0]["content"])
        return LessonChatDigest(summaries=[LessonChatDigestItem(kp_id=target, summary=f"第{len(prompts)}轮独立摘要")])

    monkeypatch.setattr(lesson_chat_summary, "resolve_and_call_ai_json", digest)
    for kid in [env.kps[0].id, env.kps[1].id, env.kps[0].id]:
        target = kid
        env.ids = [str(kid)]
        assert (await post(client, env)).status_code == 200
        async with async_session_factory() as db:
            await db.execute(
                update(LessonChatConversation)
                .where(LessonChatConversation.lesson_id == env.lesson.id)
                .values(updated_at=now() - timedelta(minutes=30))
            )
            await db.commit()
            assert await lesson_chat_summary.run_lesson_chat_summaries(db) == 1
    async with async_session_factory() as db:
        conv = await db.scalar(select(LessonChatConversation).where(LessonChatConversation.lesson_id == env.lesson.id))
        summaries = list(
            (await db.scalars(select(LessonChatSummary).where(LessonChatSummary.conversation_id == conv.id))).all()
        )
        assert {row.kp_id: row.summary for row in summaries} == {
            env.kps[0].id: "第3轮独立摘要",
            env.kps[1].id: "第2轮独立摘要",
        }
        assert conv.summary_upto_seq == 6
    assert "第1轮独立摘要" in prompts[2]
    assert "第2轮独立摘要" not in prompts[2]


async def test_concurrent_turn_is_rejected(client, env, monkeypatch):
    import asyncio

    started = asyncio.Event()
    release = asyncio.Event()
    base = lesson_chat.AgentRunner

    class SlowRunner(base):
        async def run(self, **kwargs):
            started.set()
            await release.wait()
            return await super().run(**kwargs)

    monkeypatch.setattr(lesson_chat, "AgentRunner", SlowRunner)
    first = asyncio.create_task(post(client, env))
    try:
        await asyncio.wait_for(started.wait(), 5)
        second = await post(client, env)
        assert second.status_code == 409
    finally:
        release.set()
    assert (await first).status_code == 200
    result = (await client.get(f"/api/v1/easy-lessons/{env.lesson.id}/chat")).json()
    assert len(result["messages"]) == 2


async def test_multi_kp_snapshots_and_preferences_keep_their_labels(client, env):
    async with async_session_factory() as db:
        db.add_all(
            [
                KpLearningSnapshot(
                    user_id=env.user.id, kp_id=env.kps[0].id, summary="条件概率快照标记", summary_status="ready"
                ),
                KpLearningSnapshot(
                    user_id=env.user.id, kp_id=env.kps[1].id, summary="贝叶斯快照标记", summary_status="ready"
                ),
            ]
        )
        await db.execute(
            update(Outline)
            .where(Outline.id == env.lesson.outline_id)
            .values(learning_preferences={"style_note": "偏好人数表标记"})
        )
        await db.execute(
            update(KnowledgePoint).where(KnowledgePoint.id == env.kps[0].id).values(user_note="条件人群备注标记")
        )
        await db.commit()
    assert (await post(client, env)).status_code == 200
    prompt = env.captured[-1][0]["content"]
    assert "条件概率快照标记" in prompt and "贝叶斯快照标记" in prompt
    assert "偏好人数表标记" in prompt and "条件人群备注标记" in prompt
    assert "统计学" in prompt
    # Shared multi-KP renderer pairs each snapshot with its knowledge-point title.
    block = prompt[prompt.index("# Knowledge-point learning snapshots") :]
    assert "条件概率" in block and "贝叶斯定理" in block
