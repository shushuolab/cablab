"""辩论 API 状态机、断点重试、身份隔离和学习材料。"""

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from app.api.deps import get_current_user
from app.core.clock import now
from app.core.database import async_session_factory, engine
from app.core.security import get_password_hash
from app.main import app
from app.models.debate import DebateMessage, DebateSession, DebateSummary
from app.models.knowledge_point import KnowledgePoint
from app.models.kp_snapshot import KpLearningSnapshot
from app.models.outline import Outline
from app.models.user import User
from app.schemas.debate import (
    DebateCustomCheck,
    DebateJudgment,
    DebateLearningItem,
    DebateRecap,
    DebateSpeech,
    DebateTopic,
    DebateVerification,
)
from app.services import debate, debate_ai, kp_snapshot
from app.services.ai_call import AIResponseError
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture(autouse=True)
async def dispose():
    yield
    await engine.dispose()


@pytest_asyncio.fixture
async def env(monkeypatch):
    async with async_session_factory() as db:
        user = User(username=f"debate_{uuid4().hex[:10]}", password_hash=get_password_hash("test"), nickname="辩论测试")
        db.add(user)
        await db.flush()
        outline = Outline(user_id=user.id, domain="软件架构", depth_type="basic", chapters_json=[])
        db.add(outline)
        await db.flush()
        kp = KnowledgePoint(
            outline_id=outline.id, chapter_index=0, order_index=0, title="架构选型", description="单体与微服务的取舍"
        )
        db.add(kp)
        await db.commit()
        result = SimpleNamespace(
            user=user, outline=outline, kp=kp, calls=[], fail=None, verify=False, captured=[], speeches=[]
        )

    async def current_user():
        return result.user

    app.dependency_overrides[get_current_user] = current_user
    monkeypatch.setattr(debate, "dispatch", lambda _row: None)

    async def prepare(db, uid, context, on_stage):
        result.calls.append("prepare")
        await on_stage("researching")
        return DebateTopic(
            suitable=True,
            title=context.get("custom_title") or "初创团队应该采用微服务吗？",
            context="5人团队，业务验证期",
            pro_position="应该采用微服务",
            con_position="应先采用单体架构",
            kp_ids=[kp.id],
            facts=["假设团队5人"],
            boundaries=["比较未来半年的交付速度与维护成本"],
        )

    async def check_custom_topic(db, uid, context):
        result.calls.append("custom_check")
        return DebateCustomCheck(suitable=True)

    async def speech(db, uid, context, *, assist=False):
        result.calls.append("assist" if assist else "opponent")
        result.speeches.append((assist, context))
        if result.fail == "assist" and assist:
            raise AIResponseError("故障")
        if result.fail == "opponent" and not assist:
            raise AIResponseError("故障")
        return DebateSpeech(
            content="可以先拆分变化最快的模块，避免全面拆分。" if assist else "拆分也会增加部署与排障成本。"
        )

    async def judge(db, uid, context):
        result.calls.append("judge")
        result.captured.append(context)
        assert "user_side" not in context and "user_profile" not in context and "opponent_level" not in context
        assert all("origin" not in m for m in context["recent_messages"])
        if result.fail == "judge":
            raise AIResponseError("故障")
        current = context["recent_messages"][-1]
        assert context["current_message"] == current and context["current_message_id"] == current["id"]
        return DebateJudgment(
            impact=2 if current["side"] == "pro" else 0,
            reason="明确了适用条件，论证有所推进",
            evidence_message_ids=[current["id"]],
            verification=DebateVerification(verdict="uncertain", findings="未能确认，不据此定分")
            if result.verify
            else None,
        )

    async def recap(db, uid, context):
        result.calls.append("recap")
        return DebateRecap(
            key_argument="区分全面拆分与按需拆分。",
            improvement="应补充部署成本的比较。",
            takeaway="架构选型依赖业务约束。",
            learning_items=[
                DebateLearningItem(kp_id=kp.id, summary="用户参与架构取舍讨论；AI代打不作为独立掌握证据。")
            ],
        )

    for name, method in (
        ("prepare", prepare),
        ("check_custom_topic", check_custom_topic),
        ("speech", speech),
        ("judge", judge),
        ("recap", recap),
    ):
        monkeypatch.setattr(debate_ai, name, method)
    yield result
    app.dependency_overrides.pop(get_current_user, None)
    async with async_session_factory() as db:
        await db.execute(delete(KnowledgePoint).where(KnowledgePoint.id == kp.id))
        await db.execute(delete(Outline).where(Outline.id == outline.id))
        await db.execute(delete(User).where(User.id == user.id))
        await db.commit()


@pytest_asyncio.fixture
async def client(env):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def run(sid):
    async with async_session_factory() as db:
        row = await db.get(DebateSession, sid)
        revision = row.revision
    await debate.run(sid, revision)


async def new(client, env, side="pro", opponent_level="standard", round_limit=5):
    response = await client.post(
        "/api/v1/debates",
        json={
            "outline_id": str(env.outline.id),
            "request_id": str(uuid4()),
            "mascot": "glyph",
            "round_limit": round_limit,
        },
    )
    assert response.status_code == 201, response.text
    sid = response.json()["id"]
    await run(sid)
    response = await client.post(f"/api/v1/debates/{sid}/start", json={"side": side, "opponent_level": opponent_level})
    assert response.status_code == 200, response.text
    await run(sid)
    return sid


async def test_create_idempotent_ownership_and_preparation(client, env):
    body = {"outline_id": str(env.outline.id), "request_id": str(uuid4()), "mascot": "fold"}
    a, b = await asyncio.gather(client.post("/api/v1/debates", json=body), client.post("/api/v1/debates", json=body))
    assert a.status_code == b.status_code == 201
    assert a.json()["id"] == b.json()["id"]
    sid = a.json()["id"]
    assert a.json()["opponent_mascot"] != "fold"
    await run(sid)
    assert (await client.get(f"/api/v1/debates/{sid}")).json()["status"] == "ready"
    assert (await client.get(f"/api/v1/debates/{uuid4()}")).status_code == 404
    assert (
        await client.post("/api/v1/debates", json={**body, "outline_id": str(uuid4()), "request_id": str(uuid4())})
    ).status_code == 404


async def test_source_versions_survive_reload_and_judgment_without_public_body_leak(client, env, monkeypatch):
    from app.services.web_evidence import saved_web_sources, with_web_sources

    from tests.test_web_evidence_units import source

    first, second = source(), source("Second read of the same URL", 1)
    original_prepare, original_judge = debate_ai.prepare, debate_ai.judge

    async def prepare(*args):
        value = await original_prepare(*args)
        value._web_evidence = (first,)
        return value

    async def judge(*args):
        value = await original_judge(*args)
        value._web_evidence = (first, second)
        return value

    monkeypatch.setattr(debate_ai, "prepare", prepare)
    monkeypatch.setattr(debate_ai, "judge", judge)
    sid = await new(client, env, round_limit=3)
    path = f"/api/v1/debates/{sid}"
    assert (
        await client.post(path + "/messages", json={"request_id": str(uuid4()), "content": "按需拆分模块"})
    ).status_code == 200
    await run(sid)
    async with async_session_factory() as db:
        row = await db.get(DebateSession, sid)
        assert saved_web_sources(row.topic) == [first, second]
        assert row.score_events  # Receipts and completed scoring persisted in the same transition.
        internal = await debate.context_for(db, row)
        assert internal["topic"]["web_evidence"]
        revision, scores = row.revision, row.score_events

    async def interrupted(_db, row):
        row.topic = with_web_sources(row.topic, [source("Uncommitted read", 2)])
        row.score_events = []
        raise RuntimeError("Interrupted before commit")

    with pytest.raises(RuntimeError, match="Interrupted before commit"):
        await debate.mutate(UUID(sid), revision, interrupted)
    assert not await debate.mutate(UUID(sid), revision - 1, interrupted)
    async with async_session_factory() as db:
        row = await db.get(DebateSession, sid)
        assert saved_web_sources(row.topic) == [first, second]
        assert row.score_events == scores
    public = (await client.get(path)).json()
    assert "web_evidence" not in public["topic"]
    assert first.text not in json.dumps(public) and second.text not in json.dumps(public)


async def test_turn_order_and_retry_does_not_rejudge_user(client, env):
    sid = await new(client, env)
    body = {"content": "可以按需拆分变化最快的模块。", "request_id": str(uuid4())}
    path = f"/api/v1/debates/{sid}"
    env.fail = "opponent"
    assert (await client.post(path + "/messages", json=body)).status_code == 200
    await run(sid)
    first = (await client.get(path)).json()
    assert first["balance"] == 8 and first["error"] and len(first["messages"]) == 1
    assert env.calls.count("judge") == 1
    env.fail = None
    assert (await client.post(path + "/retry")).status_code == 200
    await run(sid)
    final = (await client.get(path)).json()
    assert final["phase"] == "awaiting_user" and len(final["messages"]) == 2
    assert env.calls.count("judge") == 2
    assert (await client.post(path + "/messages", json=body)).status_code == 200
    await run(sid)
    assert len((await client.get(path)).json()["messages"]) == 2


async def test_con_side_opens_with_ai_and_assist_limit(client, env):
    sid = await new(client, env, "con")
    path = f"/api/v1/debates/{sid}"
    first = (await client.get(path)).json()
    assert first["messages"][0]["side"] == "pro" and first["messages"][0]["origin"] == "opponent"
    for _ in range(2):
        request = {"request_id": str(uuid4())}
        assert (await client.post(path + "/assist", json=request)).status_code == 200
        await run(sid)
        assert (await client.post(path + "/assist", json=request)).status_code == 200
    assert (await client.post(path + "/assist", json={"request_id": str(uuid4())})).status_code == 409
    assert (await client.get(path)).json()["assists_remaining"] == 0


@pytest.mark.parametrize("legacy_verifying", [False, True])
async def test_judge_failure_and_legacy_verifying_retry_preserve_message(client, env, legacy_verifying):
    sid = await new(client, env)
    path = f"/api/v1/debates/{sid}"
    env.fail = "judge"
    await client.post(path + "/messages", json={"content": "跨服务事务需要额外处理。", "request_id": str(uuid4())})
    await run(sid)
    first = (await client.get(path)).json()
    assert first["balance"] == 0 and first["messages"][0]["judgment"] is None
    if legacy_verifying:
        async with async_session_factory() as db:
            row = await db.get(DebateSession, sid)
            row.phase = "verifying"
            await db.commit()
    env.fail, env.verify = None, True
    await client.post(path + "/retry")
    await run(sid)
    result = (await client.get(path)).json()
    assert result["phase"] == "awaiting_user" and len(result["messages"]) == 2
    assert env.calls.count("judge") == 3
    assert result["messages"][0]["judgment"]["verification"]["verdict"] == "uncertain"


async def test_judge_always_receives_full_transcript_without_identity(client, env):
    sid = await new(client, env)
    path = f"/api/v1/debates/{sid}"
    older_ids = []
    async with async_session_factory() as db:
        # Legacy sessions can exceed the new seven-round limit, too.
        for sequence in range(1, 15):
            message = DebateMessage(
                session_id=sid,
                request_id=uuid4(),
                sequence=sequence,
                side="pro" if sequence % 2 else "con",
                origin="assist" if sequence % 2 else "opponent",
                content=f"第{sequence}条历史论证",
                judgment={"impact": 0, "verification": {"verdict": "uncertain", "findings": "证据不足", "sources": []}}
                if sequence == 1
                else {"impact": 0},
            )
            db.add(message)
            await db.flush()
            older_ids.append(str(message.id))
        row = await db.get(DebateSession, sid)
        row.ledger = [{"claim": "旧账本不再使用"}]
        await db.commit()

    env.verify = True
    await client.post(path + "/messages", json={"content": "还应比较运维成本。", "request_id": str(uuid4())})
    await run(sid)
    result = (await client.get(path)).json()
    assert result["error"] is None and result["phase"] == "awaiting_user"
    contexts = env.captured
    assert [m["id"] for m in contexts[0]["recent_messages"][:14]] == older_ids
    assert [len(c["recent_messages"]) for c in contexts] == [15, 16]
    assert contexts[0]["previous_verifications"][0]["message_id"] == older_ids[0]
    assert len(contexts[1]["previous_verifications"]) == 2
    assert all("origin" not in m for context in contexts for m in context["recent_messages"])
    assert all("user_side" not in c and "opponent_level" not in c and "ledger" not in c for c in contexts)
    assert len(result["score_events"]) == 2
    assert result["messages"][-2]["judgment"]["verification"]["verdict"] == "uncertain"


async def test_matchpoint_last_response_recap_and_learning_material(client, env):
    sid = await new(client, env)
    path = f"/api/v1/debates/{sid}"
    async with async_session_factory() as db:
        row = await db.get(DebateSession, sid)
        row.round_limit = None  # 历史辩论继续采用原赛点规则。
        row.balance = 52
        await db.commit()
    await client.post(path + "/messages", json={"content": "应按实际边界拆分。", "request_id": str(uuid4())})
    await run(sid)
    result = (await client.get(path)).json()
    assert result["winner"] == "pro" and result["status"] == "finished"
    assert result["messages"][-1]["origin"] == "opponent"  # 落后方的最后回应已发生
    assert result["recap"] and env.calls[-1] == "recap"
    async with async_session_factory() as db:
        material = await db.scalar(select(DebateSummary).where(DebateSummary.session_id == sid))
        snapshot = await db.scalar(select(KpLearningSnapshot).where(KpLearningSnapshot.kp_id == env.kp.id))
        assert material and snapshot.merge_pending
        text, watermarks, has_material, _ = await kp_snapshot._collect_material(db, snapshot)
        assert has_material and "针锋相对" in text and watermarks["merged_debate_until"]
    assert (await client.post(path + "/rematch", json={"request_id": str(uuid4())})).status_code == 404


async def test_concession_is_idempotent_and_invalidates_old_worker(client, env):
    sid = await new(client, env)
    path = f"/api/v1/debates/{sid}"
    async with async_session_factory() as db:
        revision = (await db.get(DebateSession, sid)).revision
    assert (await client.post(path + "/concede")).status_code == 200
    await debate.run(sid, revision)  # 旧 worker 不能写回
    await run(sid)
    a = (await client.post(path + "/concede")).json()
    assert a["winner"] == "con" and a["finish_reason"] == "conceded" and a["recap"]
    assert env.calls.count("recap") == 1
    assert (
        await client.post(path + "/messages", json={"content": "继续", "request_id": str(uuid4())})
    ).status_code == 409


async def test_orphan_processing_requires_explicit_retry(client, env):
    sid = await new(client, env)
    path = f"/api/v1/debates/{sid}"
    await client.post(path + "/messages", json={"content": "按需拆分", "request_id": str(uuid4())})
    interrupted = (await client.get(path)).json()
    assert interrupted["error"] and interrupted["messages"][0]["judgment"] is None
    await client.post(path + "/retry")
    await run(sid)
    assert (await client.get(path)).json()["phase"] == "awaiting_user"


async def test_cross_session_references_are_rejected(client, env):
    from app.schemas.debate import DebateJudgment

    with pytest.raises(AIResponseError):
        debate.validate_judgment(DebateJudgment(impact=1, reason="理由", evidence_message_ids=[uuid4()]), set())


async def test_assist_failure_does_not_charge_and_retry_submits_once(client, env):
    sid = await new(client, env)
    path = f"/api/v1/debates/{sid}"
    body = {"request_id": str(uuid4())}
    env.fail = "assist"
    await client.post(path + "/assist", json=body)
    await run(sid)
    failed = (await client.get(path)).json()
    assert failed["assists_remaining"] == 2 and not failed["messages"]
    env.fail = None
    await client.post(path + "/retry")
    await run(sid)
    await client.post(path + "/assist", json=body)
    result = (await client.get(path)).json()
    assert result["assists_remaining"] == 1 and len(result["messages"]) == 2


async def test_parallel_different_turns_only_accepts_one(client, env):
    sid = await new(client, env)
    path = f"/api/v1/debates/{sid}/messages"
    responses = await asyncio.gather(
        *[client.post(path, json={"content": f"发言{i}", "request_id": str(uuid4())}) for i in range(2)]
    )
    assert sorted(r.status_code for r in responses) == [200, 409]
    await run(sid)


async def test_other_user_cannot_read_or_mutate_session(client, env):
    sid = await new(client, env)

    async def stranger():
        return SimpleNamespace(id=uuid4())

    app.dependency_overrides[get_current_user] = stranger
    path = f"/api/v1/debates/{sid}"
    assert (await client.get(path)).status_code == 404
    assert (await client.post(path + "/concede")).status_code == 404
    assert (await client.get(path + "/messages")).status_code == 404


async def test_identical_argument_cannot_score_again(client, env):
    sid = await new(client, env)
    path = f"/api/v1/debates/{sid}"
    for _ in range(2):
        await client.post(
            path + "/messages", json={"content": "应当根据业务边界按需拆分。", "request_id": str(uuid4())}
        )
        await run(sid)
    result = (await client.get(path)).json()
    assert result["balance"] == 8
    assert result["messages"][-2]["judgment"]["impact"] == 0


async def test_opponent_level_persists_and_does_not_affect_assist_or_judge(client, env):
    sid = await new(client, env, side="con", opponent_level="expert")
    path = f"/api/v1/debates/{sid}"
    assert (await client.get(path)).json()["opponent_level"] == "expert"
    assert env.speeches[0][1]["opponent_level"] == "expert"
    assert (await client.post(path + "/start", json={"side": "con", "opponent_level": "expert"})).status_code == 200
    assert (await client.post(path + "/start", json={"side": "con", "opponent_level": "beginner"})).status_code == 409
    assert (await client.post(path + "/start", json={"side": "con", "opponent_level": "invented"})).status_code == 422
    await client.post(path + "/assist", json={"request_id": str(uuid4())})
    await run(sid)
    assert all("opponent_level" not in context for assist, context in env.speeches if assist)
    assert all(context["opponent_level"] == "expert" for assist, context in env.speeches if not assist)


async def test_unsuitable_topic_never_enters_side_selection(client, env, monkeypatch):
    async def unsuitable(*_args):
        return DebateTopic(suitable=False, reason="暂未形成双方都能合理论证的辩题，请换个学习目标试试。")

    monkeypatch.setattr(debate_ai, "prepare", unsuitable)
    response = await client.post(
        "/api/v1/debates",
        json={
            "outline_id": str(env.outline.id),
            "request_id": str(uuid4()),
            "mascot": "glyph",
        },
    )
    sid = response.json()["id"]
    await run(sid)
    result = (await client.get(f"/api/v1/debates/{sid}")).json()
    assert result["status"] == result["phase"] == "unsupported"
    assert result["topic"]["reason"] and not result["messages"]
    assert (await client.post(f"/api/v1/debates/{sid}/start", json={"side": "pro"})).status_code == 409


async def test_custom_topic_requires_setup_and_keeps_confirmed_title_and_positions(client, env):
    title = "初创团队是否应该采用微服务？"
    response = await client.post(
        "/api/v1/debates", json={"outline_id": str(env.outline.id), "request_id": str(uuid4()), "custom_title": title}
    )
    assert response.status_code == 201
    sid = response.json()["id"]
    path = f"/api/v1/debates/{sid}"
    await run(sid)
    ready = (await client.get(path)).json()
    assert ready["custom_title"] == ready["topic"]["title"] == title
    assert ready["status"] == "ready" and ready["phase"] == "editing"
    assert env.calls == ["custom_check", "prepare"]
    assert (await client.post(path + "/start", json={"side": "pro"})).status_code == 409
    setup = {"context": "  三人团队，优先快速交付。  ", "boundaries": [" 比较未来三个月的成本 "]}
    assert (await client.put(path + "/setup", json={**setup, "title": "另一个题目"})).status_code == 422
    result = await client.put(path + "/setup", json=setup)
    assert result.status_code == 200
    topic = result.json()["topic"]
    assert result.json()["phase"] == "choosing"
    assert topic["title"] == title and topic["pro_position"] == ready["topic"]["pro_position"]
    assert topic["context"] == "三人团队，优先快速交付。"
    assert topic["boundaries"] == ["比较未来三个月的成本"] and topic["facts"] == []
    assert (await client.put(path + "/setup", json=setup)).status_code == 200
    assert (await client.put(path + "/setup", json={**setup, "context": "另一场景"})).status_code == 409
    assert env.calls == ["custom_check", "prepare"]  # 编辑不重新调用 AI 校验辩题。
    assert (await client.post(path + "/start", json={"side": "pro"})).status_code == 200
    assert (await client.put(path + "/setup", json=setup)).status_code == 409
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=uuid4())
    assert (await client.put(path + "/setup", json=setup)).status_code == 404


async def test_custom_factual_topic_rejection_preserves_input_and_suggests_revision(client, env, monkeypatch):
    async def reject(*_args):
        return DebateCustomCheck(
            suitable=False,
            reason="这是定义类问题，双方缺少可论证的分歧。",
            suggested_title="初创团队是否应该采用微服务？",
        )

    monkeypatch.setattr(debate_ai, "check_custom_topic", reject)
    response = await client.post(
        "/api/v1/debates",
        json={"outline_id": str(env.outline.id), "request_id": str(uuid4()), "custom_title": "什么是微服务？"},
    )
    sid = response.json()["id"]
    await run(sid)
    result = (await client.get(f"/api/v1/debates/{sid}")).json()
    assert result["status"] == "unsupported" and result["custom_title"] == "什么是微服务？"
    assert result["topic"]["suggested_title"] == "初创团队是否应该采用微服务？"
    assert "定义类" in result["topic"]["reason"] and "prepare" not in env.calls


async def test_custom_request_is_not_replaced_by_pending_ai_or_another_custom_topic(client, env):
    base = {"outline_id": str(env.outline.id), "request_id": str(uuid4())}
    ai = await client.post("/api/v1/debates", json=base)
    body = {**base, "request_id": str(uuid4()), "custom_title": "初创团队是否应该采用微服务？"}
    custom = await client.post("/api/v1/debates", json=body)
    assert ai.status_code == custom.status_code == 201 and ai.json()["id"] != custom.json()["id"]
    again = await client.post("/api/v1/debates", json={**body, "request_id": str(uuid4())})
    assert again.json()["id"] != custom.json()["id"]
    assert (
        await client.post("/api/v1/debates", json={**body, "custom_title": "应该优先拆分服务吗？"})
    ).status_code == 409
    assert (
        await client.post(
            "/api/v1/debates", json={**body, "request_id": str(uuid4()), "custom_title": "应该优先拆分服务吗？"}
        )
    ).status_code == 201


async def test_custom_topic_cannot_be_silently_rewritten_by_ai(client, env, monkeypatch):
    async def rewrite(*_args):
        return DebateTopic(
            suitable=True,
            title="被改写的题目",
            context="同一团队",
            pro_position="支持",
            con_position="反对",
            kp_ids=[env.kp.id],
            boundaries=["讨论半年内的成本"],
        )

    monkeypatch.setattr(debate_ai, "prepare", rewrite)
    response = await client.post(
        "/api/v1/debates",
        json={
            "outline_id": str(env.outline.id),
            "request_id": str(uuid4()),
            "custom_title": "初创团队是否应该采用微服务？",
        },
    )
    sid = response.json()["id"]
    await run(sid)
    result = (await client.get(f"/api/v1/debates/{sid}")).json()
    assert result["error"] and result["status"] == "preparing" and result["topic"] is None


@pytest.mark.parametrize("title", ["", "   ", "题" * 49])
async def test_custom_title_invalid_input_is_rejected(client, env, title):
    assert (
        await client.post(
            "/api/v1/debates",
            json={"outline_id": str(env.outline.id), "request_id": str(uuid4()), "custom_title": title},
        )
    ).status_code == 422


async def test_history_categories_paginate_before_limit_and_isolate_user(client, env):

    async with async_session_factory() as db:
        rows = []
        for i in range(57):
            row = DebateSession(
                user_id=env.user.id,
                outline_id=env.outline.id,
                request_id=uuid4(),
                goal_name="架构",
                user_mascot="glyph",
                opponent_mascot="fold",
                status="active" if i < 2 else "finished",
                phase="awaiting_user" if i < 2 else "finished",
                created_at=now() + timedelta(seconds=i),
            )
            db.add(row)
            rows.append(row)
        stranger = User(username=f"history_{uuid4().hex[:10]}", password_hash="unused", nickname="其他用户")
        db.add(stranger)
        await db.flush()
        db.add(
            DebateSession(
                user_id=stranger.id,
                outline_id=env.outline.id,
                request_id=uuid4(),
                goal_name="其他用户",
                user_mascot="glyph",
                opponent_mascot="fold",
                status="active",
                phase="awaiting_user",
            )
        )
        await db.commit()
        old_ids = {str(r.id) for r in rows[:2]}
        expected = [str(r.id) for r in reversed(rows[2:])]
    try:
        ongoing = (await client.get("/api/v1/debates?category=ongoing")).json()
        assert {r["id"] for r in ongoing["sessions"]} == old_ids
        assert ongoing["has_more"] is False
        actual = []
        for offset in (0, 20, 40):
            result = (await client.get(f"/api/v1/debates?category=finished&limit=20&offset={offset}")).json()
            actual += [r["id"] for r in result["sessions"]]
            assert result["has_more"] is (offset < 40)
        assert actual == expected
        for query in ("category=unknown", "offset=-1", "limit=0", "limit=51"):
            assert (await client.get(f"/api/v1/debates?{query}")).status_code == 422
    finally:
        async with async_session_factory() as db:
            await db.execute(delete(User).where(User.id == stranger.id))
            await db.commit()


@pytest.mark.parametrize("status", ["preparing", "ready", "active"])
async def test_delete_ongoing_cancels_task_cascades_and_prevents_worker_writeback(client, env, status):
    sid = await new(client, env)
    async with async_session_factory() as db:
        row = await db.get(DebateSession, sid)
        row.status = status
        revision = row.revision
        db.add(
            DebateMessage(
                session_id=row.id, request_id=uuid4(), sequence=1, side="pro", origin="user", content="测试发言"
            )
        )
        await db.commit()
        assert await db.scalar(select(DebateMessage.id).where(DebateMessage.session_id == sid))
    task = asyncio.create_task(asyncio.Event().wait())
    debate._tasks[row.id] = task
    try:
        assert (await client.delete(f"/api/v1/debates/{sid}")).status_code == 204
        await asyncio.sleep(0)
        assert task.cancelled()
        assert not debate.has_live_task(row.id)
        assert (await client.get(f"/api/v1/debates/{sid}")).status_code == 404
        assert not await debate.mutate(row.id, revision, lambda _, r: setattr(r, "phase", "opponent"))
        async with async_session_factory() as db:
            assert not await db.scalar(select(DebateMessage.id).where(DebateMessage.session_id == sid))
            assert not await db.scalar(select(DebateSummary.id).where(DebateSummary.session_id == sid))
    finally:
        task.cancel()
        debate._tasks.pop(row.id, None)


async def test_delete_rejects_finished_and_other_users(client, env):
    sid = await new(client, env)
    async with async_session_factory() as db:
        row = await db.get(DebateSession, sid)
        row.status = "finished"
        await db.commit()
    assert (await client.delete(f"/api/v1/debates/{sid}")).status_code == 409
    assert (await client.get(f"/api/v1/debates/{sid}")).status_code == 200
    stranger = SimpleNamespace(id=uuid4())
    app.dependency_overrides[get_current_user] = lambda: stranger
    assert (await client.delete(f"/api/v1/debates/{sid}")).status_code == 404
    app.dependency_overrides[get_current_user] = lambda: env.user


@pytest.mark.parametrize("custom_title", [None, "初创团队是否应该采用微服务？"])
async def test_many_creations_allowed_and_replay_is_idempotent(client, env, custom_title):
    body = {
        "outline_id": str(env.outline.id),
        "request_id": str(uuid4()),
        "mascot": "glyph",
        "custom_title": custom_title,
    }
    first = await client.post("/api/v1/debates", json=body)
    assert first.status_code == 201
    for _ in range(12):
        response = await client.post("/api/v1/debates", json={**body, "request_id": str(uuid4())})
        assert response.status_code == 201
    replay = await client.post("/api/v1/debates", json=body)
    assert replay.status_code == 201 and replay.json()["id"] == first.json()["id"]
    assert len((await client.get("/api/v1/debates")).json()["sessions"]) == 13
    assert env.calls == []


async def test_invalid_creation_does_not_create_session(client, env):
    result = await client.post(
        "/api/v1/debates", json={"outline_id": str(uuid4()), "request_id": str(uuid4()), "mascot": "glyph"}
    )
    assert result.status_code == 404
    assert (await client.get("/api/v1/debates")).json()["sessions"] == []


async def test_rejected_custom_topic_does_not_block_next_creation(client, env, monkeypatch):
    async def reject(*_args):
        return DebateCustomCheck(suitable=False, reason="这是定义类问题，双方缺少分歧。")

    monkeypatch.setattr(debate_ai, "check_custom_topic", reject)
    body = {
        "outline_id": str(env.outline.id),
        "request_id": str(uuid4()),
        "mascot": "glyph",
        "custom_title": "微服务是什么？",
    }
    created = await client.post("/api/v1/debates", json=body)
    assert created.status_code == 201
    await run(created.json()["id"])
    assert (await client.get(f"/api/v1/debates/{created.json()['id']}")).json()["status"] == "unsupported"
    response = await client.post("/api/v1/debates", json={**body, "request_id": str(uuid4())})
    assert response.status_code == 201


async def test_concurrent_distinct_creations_are_allowed(client, env):
    responses = await asyncio.gather(
        *[
            client.post(
                "/api/v1/debates",
                json={"outline_id": str(env.outline.id), "request_id": str(uuid4()), "mascot": "glyph"},
            )
            for _ in range(12)
        ]
    )
    assert all(response.status_code == 201 for response in responses)
    assert len({response.json()["id"] for response in responses}) == 12


async def test_preparation_retry_is_available_after_many_creations(client, env):
    ids = []
    for _ in range(12):
        response = await client.post(
            "/api/v1/debates", json={"outline_id": str(env.outline.id), "request_id": str(uuid4()), "mascot": "glyph"}
        )
        assert response.status_code == 201
        ids.append(response.json()["id"])
    async with async_session_factory() as db:
        row = await db.get(DebateSession, UUID(ids[0]))
        row.error = "准备已中断，可重试"
        revision = row.revision
        await db.commit()
    assert (await client.post(f"/api/v1/debates/{ids[0]}/retry")).status_code == 200
    async with async_session_factory() as db:
        row = await db.get(DebateSession, UUID(ids[0]))
        assert row.error is None and row.revision == revision + 1


async def test_concurrent_idempotent_creation_only_creates_one_session(client, env):
    body = {"outline_id": str(env.outline.id), "request_id": str(uuid4()), "mascot": "glyph"}
    first, second = await asyncio.gather(*[client.post("/api/v1/debates", json=body) for _ in range(2)])
    assert first.status_code == second.status_code == 201
    assert first.json()["id"] == second.json()["id"]


@pytest.mark.parametrize("round_limit,side", [(3, "pro"), (3, "con"), (5, "con"), (7, "pro")])
async def test_fixed_rounds_finish_only_after_all_turns(client, env, monkeypatch, round_limit, side):
    async def speech(db, uid, context, *, assist=False):
        env.speeches.append((assist, context))
        return DebateSpeech(content=f"针对第{len(context['recent_messages']) + 1}次交锋补充独立依据。")

    async def judge(db, uid, context):
        current = context["recent_messages"][-1]
        return DebateJudgment(impact=3 if current["side"] == "pro" else -3, reason="论证推进了比较")

    monkeypatch.setattr(debate_ai, "speech", speech)
    monkeypatch.setattr(debate_ai, "judge", judge)
    sid = await new(client, env, side=side, round_limit=round_limit)
    path = f"/api/v1/debates/{sid}"
    for turn in range(round_limit):
        body = {"content": f"第{turn + 1}轮，给出新的比较依据。", "request_id": str(uuid4())}
        assert (await client.post(path + "/messages", json=body)).status_code == 200
        await run(sid)
        result = (await client.get(path)).json()
        count = min(round_limit * 2, (turn + 1) * 2 + (side == "con"))
        assert result["scored_turns"] == count
        assert len({event["id"] for event in result["score_events"]}) == count
        assert result["scores"] == {"pro": count * 3, "con": 0}
        assert all(event["side"] == "pro" and event["points"] == 3 for event in result["score_events"])
        assert result["round_number"] == min(round_limit, count // 2 + 1)
        assert result["match_point"] is None
        if turn < round_limit - 1:
            assert result["status"] == "active" and result["winner"] is None
        else:
            assert result["status"] == "finished" and result["winner"] == "pro"
            assert result["finish_reason"] == "round_limit" and result["recap"]
        await client.post(path + "/messages", json=body)  # 网络重试不能多出球或发言。
        await run(sid)
        assert (await client.get(path)).json()["scored_turns"] == count
    assert (await client.post(path + "/messages", json={**body, "request_id": str(uuid4())})).status_code == 409
    assert env.speeches[-1][1]["last_response"] is True
    assert env.speeches[-1][1]["round_number"] == round_limit


async def test_fixed_rounds_zero_scores_still_finish_as_draw(client, env, monkeypatch):
    async def judge(db, uid, context):
        return DebateJudgment(impact=0, reason="暂无有效推进")

    monkeypatch.setattr(debate_ai, "judge", judge)
    sid = await new(client, env, round_limit=3)
    path = f"/api/v1/debates/{sid}"
    for turn in range(3):
        await client.post(path + "/messages", json={"content": f"比较依据{turn}", "request_id": str(uuid4())})
        await run(sid)
    result = (await client.get(path)).json()
    assert result["status"] == "finished" and result["finish_reason"] == "draw"
    assert result["winner"] is None and result["scores"] == {"pro": 0, "con": 0}
    assert result["scored_turns"] == 6 and result["recap"]
    assert all(event["side"] is None and event["points"] == 0 for event in result["score_events"])


async def test_round_selection_validation_and_request_identity(client, env):
    body = {"outline_id": str(env.outline.id), "request_id": str(uuid4()), "round_limit": 3}
    for invalid in [0, 1, 4, 8, None]:
        assert (await client.post("/api/v1/debates", json={**body, "round_limit": invalid})).status_code == 422
    response = await client.post("/api/v1/debates", json=body)
    assert response.status_code == 201 and response.json()["round_limit"] == 3
    assert (await client.post("/api/v1/debates", json={**body, "round_limit": 7})).status_code == 409
    assert (await client.post("/api/v1/debates", json=body)).json()["id"] == response.json()["id"]
    custom = await client.post(
        "/api/v1/debates",
        json={**body, "request_id": str(uuid4()), "custom_title": "应该采用微服务吗？", "round_limit": 7},
    )
    assert custom.status_code == 201 and custom.json()["round_limit"] == 7
