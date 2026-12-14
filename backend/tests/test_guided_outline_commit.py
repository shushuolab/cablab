"""AI 引导式创建 commit 物化测试(真实 study_plan_generation AI 调用)。

覆盖: 完整草稿 -> Outline/KnowledgePoint/Plan 一次性物化(终态与自由输入
finalize 一致)、偏好与知识点期望落标准表，以及重复确认和不完整草稿的行为。
"""

from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from app.core.clock import today
from app.core.database import async_session_factory, engine
from app.main import app
from app.models.guided_outline import GuidedOutlineDraft
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.user import User
from app.schemas.ai_response import PlanGenerationResponse
from app.services import outline_service
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, update

_DOMAIN = "commit 测试围棋"


@pytest.mark.asyncio
async def test_first_count_commit_to_schedule_and_requires_confirmation(auth_client, monkeypatch):
    from app.services.daily_schedule import ensure_daily_schedule

    plan_ai = AsyncMock(
        return_value=PlanGenerationResponse(total_daily_questions=20, estimated_completion_date=today().isoformat())
    )
    monkeypatch.setattr("app.services.plan_service._call_ai_generate_plan", plan_ai)
    monkeypatch.setattr("app.services.guided_outline_agent.run_memo_round", AsyncMock())
    draft_id, _ = await _seed_committable_draft()
    async with async_session_factory() as db:
        draft = await db.get(GuidedOutlineDraft, draft_id)
        draft.initial_question_count = None
        await db.commit()
    rejected = await auth_client.post(f"/api/v1/outlines/guided/{draft_id}/commit")
    assert rejected.status_code == 409
    assert "首次学习题数" in rejected.text
    plan_ai.assert_not_awaited()
    async with async_session_factory() as db:
        draft = await db.get(GuidedOutlineDraft, draft_id)
        draft.initial_question_count = 2
        await db.commit()
    response = await auth_client.post(f"/api/v1/outlines/guided/{draft_id}/commit")
    assert response.status_code == 200, response.text
    outline_id = UUID(response.json()["outline"]["id"])
    async with async_session_factory() as db:
        plan = (await db.execute(select(Plan).where(Plan.outline_id == outline_id))).scalar_one()
        outline = await db.get(Outline, outline_id)
        draft = await db.get(GuidedOutlineDraft, draft_id)
        assert outline.ai_trace_key == draft.ai_trace_key
        assert plan.initial_question_count == 2
        assert plan.daily_minutes == 30
        schedule = await ensure_daily_schedule(db, plan)
        assert len(schedule["queue"]) == 2
        await db.commit()


@pytest.fixture(autouse=True)
def controlled_plan_ai(monkeypatch):
    monkeypatch.setattr(
        "app.services.plan_service._call_ai_generate_plan",
        AsyncMock(
            return_value=PlanGenerationResponse(total_daily_questions=20, estimated_completion_date=today().isoformat())
        ),
    )
    monkeypatch.setattr("app.services.guided_outline_agent.run_memo_round", AsyncMock())


@pytest_asyncio.fixture(autouse=True)
async def _dispose_pool():
    yield
    await engine.dispose()


@pytest_asyncio.fixture(autouse=True)
async def _reset_state():
    """清空 alice 的引导草稿和测试大纲，隔离用例数据。

    只在 setup 清理: teardown 里访问 DB 可能晚于 engine.dispose(),
    会把旧事件循环的连接还进新池, 污染下一个测试。
    """

    async with async_session_factory() as db:
        alice = (await db.execute(select(User).where(User.username == "alice"))).scalar_one()
        await db.execute(delete(GuidedOutlineDraft).where(GuidedOutlineDraft.user_id == alice.id))
        old = await db.execute(select(Outline.id).where(Outline.domain == _DOMAIN))
        for (oid,) in old.all():
            await outline_service.delete_outline(db, oid, alice.id, preserve_history=False)
        await db.refresh(alice)
        await db.commit()
    yield
    # teardown 先于 _dispose_pool 执行(LIFO), 此处访问 DB 安全;
    # 残留的 active 草稿会污染共享开发库与引导页续聊
    async with async_session_factory() as db:
        alice = (await db.execute(select(User).where(User.username == "alice"))).scalar_one()
        await db.execute(delete(GuidedOutlineDraft).where(GuidedOutlineDraft.user_id == alice.id))
        old = await db.execute(select(Outline.id).where(Outline.domain == _DOMAIN))
        for (oid,) in old.all():
            await outline_service.delete_outline(db, oid, alice.id, preserve_history=False)
        await db.refresh(alice)
        await db.commit()


@pytest_asyncio.fixture
async def auth_client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/api/v1/auth/login", json={"username": "alice", "password": "123456"})
        assert resp.status_code == 200
        client.headers["Authorization"] = f"Bearer {resp.json()['access_token']}"
        yield client


async def _seed_committable_draft(
    daily_minutes: int | None = 30, ai_notes: list | None = None
) -> tuple[UUID, list[UUID]]:
    """种一条可 commit 的完整草稿, 返回 (draft_id, 内联 KP id 列表)。"""
    kp_ids = [uuid4(), uuid4(), uuid4()]
    async with async_session_factory() as db:
        alice = (await db.execute(select(User).where(User.username == "alice"))).scalar_one()
        draft = GuidedOutlineDraft(
            user_id=alice.id,
            status="active",
            domain=_DOMAIN,
            depth_type="fundamental",
            depth_options_json=[
                {
                    "depth_type": "fundamental",
                    "label": "深入浅出",
                    "description": "d",
                    "estimated_duration": "2 周",
                }
            ],
            depth_options_status="ready",
            chapters_json=[
                {
                    "title": "入门规则",
                    "description": "棋具与基本规则",
                    "kp_status": "completed",
                    "kp_error": None,
                    "knowledge_points": [
                        {
                            "id": str(kp_ids[0]),
                            "title": "气与提子",
                            "description": "气的概念与提子规则",
                            "order_index": 0,
                            "question_context": {
                                "core_concepts": ["气", "提子"],
                                "key_terms": ["气"],
                                "common_misconceptions": ["把眼当成气"],
                            },
                            "user_note": "多讲实战例子",
                            # 参考链接: 含重复/非法条目, commit 时应被规范化
                            "references": [
                                {"url": "https://weiqi.example.com/joseki", "note": "定式变化谱, 出题核对用"},
                                {"url": "https://weiqi.example.com/joseki", "note": "重复条目应去重"},
                                {"url": "ftp://bad.example.com", "note": "非 http 应过滤"},
                                "junk-entry",
                            ],
                        },
                        {
                            "id": str(kp_ids[1]),
                            "title": "棋盘坐标",
                            "description": "坐标表示法",
                            "order_index": 1,
                            "question_context": {},
                            "user_note": None,
                        },
                    ],
                },
                {
                    "title": "基本吃子技巧",
                    "description": "征与门",
                    "kp_status": "completed",
                    "kp_error": None,
                    "knowledge_points": [
                        {
                            "id": str(kp_ids[2]),
                            "title": "征子",
                            "description": "连续打吃",
                            "order_index": 0,
                            "question_context": {},
                            "user_note": None,
                        }
                    ],
                },
            ],
            generation_status="completed",
            revision=1,
            daily_minutes=daily_minutes,
            initial_question_count=3,
            preferences_json={
                "style_tags": ["轻松幽默"],
                "style_note": "题目别太严肃",
                "general_notes": ["记性差"],
            },
            preferences_acknowledged=True,
            ai_notes_json=ai_notes,
        )
        db.add(draft)
        await db.commit()
        return draft.id, kp_ids


@pytest.mark.asyncio
async def test_commit_materializes_everything(auth_client: AsyncClient):
    draft_id, kp_ids = await _seed_committable_draft()

    resp = await auth_client.post(f"/api/v1/outlines/guided/{draft_id}/commit", timeout=120)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    outline_id = UUID(body["outline"]["id"])
    assert body["outline"]["status"] == "active"
    assert body["outline"]["is_locked"] is True
    # 深度: slug 原样 + 服务端从镜像的选项缓存解析出中文 label
    assert body["outline"]["depth_type"] == "fundamental"
    assert body["outline"]["depth_label"] == "深入浅出"
    assert body["plan"]["daily_minutes"] == 30
    # 全部章节生成状态为 completed(build_outline_response 的 DB 重建路径)
    assert all(s["status"] == "completed" for s in body["outline"]["chapter_generation_status"])

    async with async_session_factory() as db:
        outline = (await db.execute(select(Outline).where(Outline.id == outline_id))).scalar_one()
        assert outline.status == "active" and outline.is_locked is True
        assert outline.learning_preferences["style_tags"] == ["轻松幽默"]
        assert outline.depth_options_json is not None
        # children 与内联 id 一致
        children = [c for ch in outline.chapters_json for c in ch["children"]]
        assert sorted(children) == sorted(str(k) for k in kp_ids)

        kps = (await db.execute(select(KnowledgePoint).where(KnowledgePoint.outline_id == outline_id))).scalars().all()
        assert {kp.id for kp in kps} == set(kp_ids)
        noted = next(kp for kp in kps if kp.title == "气与提子")
        assert noted.user_note == "多讲实战例子"
        assert noted.question_context["core_concepts"] == ["气", "提子"]
        # 参考链接落库前规范化: 去重 + 过滤非法/垃圾条目; 无 refs 的 KP 为 NULL
        assert noted.reference_links == [{"url": "https://weiqi.example.com/joseki", "note": "定式变化谱, 出题核对用"}]
        assert all(kp.reference_links is None for kp in kps if kp.title != "气与提子")
        assert all(kp.mastery_tag == "unknown" for kp in kps)

        plan = (await db.execute(select(Plan).where(Plan.outline_id == outline_id))).scalar_one()
        assert plan.status == "active" and plan.daily_minutes == 30

        draft = (await db.execute(select(GuidedOutlineDraft).where(GuidedOutlineDraft.id == draft_id))).scalar_one()
        assert draft.status == "committed"
        assert draft.committed_outline_id == outline_id


@pytest.mark.asyncio
async def test_commit_twice_replays_same_paid_result(auth_client: AsyncClient):
    draft_id, _ = await _seed_committable_draft()
    resp = await auth_client.post(f"/api/v1/outlines/guided/{draft_id}/commit", timeout=120)
    assert resp.status_code == 200, resp.text
    first = resp.json()
    resp = await auth_client.post(f"/api/v1/outlines/guided/{draft_id}/commit", timeout=120)
    assert resp.status_code == 200
    assert resp.json() == first


@pytest.mark.asyncio
async def test_commit_incomplete_draft_rejected(auth_client: AsyncClient):
    draft_id, _ = await _seed_committable_draft(daily_minutes=None)
    resp = await auth_client.post(f"/api/v1/outlines/guided/{draft_id}/commit", timeout=120)
    assert resp.status_code == 409

    # 生成未完毕同样拒绝
    async with async_session_factory() as db:
        draft = (await db.execute(select(GuidedOutlineDraft).where(GuidedOutlineDraft.id == draft_id))).scalar_one()
        draft.daily_minutes = 30
        draft.generation_status = "generating"
        await db.commit()
    resp = await auth_client.post(f"/api/v1/outlines/guided/{draft_id}/commit", timeout=120)
    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_commit_merges_ai_notes_into_learning_preferences():
    """服务级物化: AI 备注并入 learning_preferences(独立键 ai_notes), 与风格偏好并存。

    直接调 commit_guided_draft(不经端点, 避开备注检查点轮的非确定性写入);
    计划生成仍走真实 AI(本文件既定策略)。
    """
    from app.services.guided_outline_service import commit_guided_draft

    draft_id, _kp_ids = await _seed_committable_draft(ai_notes=["内容以官方围棋规则文档为准", "用户零基础"])
    async with async_session_factory() as db:
        alice = (await db.execute(select(User).where(User.username == "alice"))).scalar_one()
        outline, _plan = await commit_guided_draft(db, draft_id, alice.id)
        await db.commit()
        prefs = dict(outline.learning_preferences)

    assert prefs["style_tags"] == ["轻松幽默"]
    assert prefs["ai_notes"] == ["内容以官方围棋规则文档为准", "用户零基础"]


@pytest.mark.asyncio
async def test_commit_copies_learning_mode():
    """草稿 learning_mode (agent 工具写入) 在 commit 时复制到 Outline。"""
    from app.services.guided_outline_service import commit_guided_draft

    draft_id, _kp_ids = await _seed_committable_draft()
    async with async_session_factory() as db:
        await db.execute(
            update(GuidedOutlineDraft).where(GuidedOutlineDraft.id == draft_id).values(learning_mode="knowledge_first")
        )
        await db.commit()
        alice = (await db.execute(select(User).where(User.username == "alice"))).scalar_one()
        outline, _plan = await commit_guided_draft(db, draft_id, alice.id)
        await db.commit()
    assert outline.learning_mode == "knowledge_first"


@pytest.mark.asyncio
async def test_count_card_is_derived_from_state_and_direct_pick_is_validated(auth_client, monkeypatch):
    agent = AsyncMock()
    monkeypatch.setattr("app.api.v1.guided_outlines.run_agent_turn", agent)
    draft_id, _ = await _seed_committable_draft()
    async with async_session_factory() as db:
        draft = await db.get(GuidedOutlineDraft, draft_id)
        draft.initial_question_count = None
        await db.commit()
    path = f"/api/v1/outlines/guided/{draft_id}"
    initial = (await auth_client.get(path)).json()
    assert initial["messages"][-1]["meta"]["card"] == "question_count_pick"
    maximum = initial["draft"]["first_question_preview"]["maximum"]
    invalid = await auth_client.post(f"{path}/initial-question-count", json={"count": maximum + 1})
    assert invalid.status_code == 422
    picked = await auth_client.post(f"{path}/initial-question-count", json={"count": 1})
    assert picked.status_code == 200, picked.text
    assert picked.json()["draft"]["initial_question_count"] == 1
    assert picked.json()["messages"][-1]["meta"]["card"] == "confirm"
    assert (await auth_client.get(path)).json() == picked.json()
    agent.assert_not_awaited()


@pytest.mark.asyncio
async def test_saving_unchanged_minutes_keeps_confirmed_first_count(auth_client):
    draft_id, _ = await _seed_committable_draft()
    response = await auth_client.post(f"/api/v1/outlines/guided/{draft_id}/minutes", json={"daily_minutes": 30})
    assert response.status_code == 200, response.text
    assert response.json()["draft"]["initial_question_count"] == 3
    assert response.json()["messages"][-1]["meta"]["card"] == "confirm"


@pytest.mark.asyncio
async def test_reconfirmed_count_gets_current_card_after_old_anchor(auth_client):
    from app.services.guided_outline_common import append_message

    draft_id, _ = await _seed_committable_draft()
    async with async_session_factory() as db:
        draft = await db.get(GuidedOutlineDraft, draft_id)
        await append_message(db, draft, "ai", "旧确认卡", meta={"card": "confirm"})
        await db.commit()
    path = f"/api/v1/outlines/guided/{draft_id}"
    changed = await auth_client.post(f"{path}/minutes", json={"daily_minutes": 20})
    assert changed.json()["messages"][-1]["meta"]["card"] == "question_count_pick"
    picked = await auth_client.post(f"{path}/initial-question-count", json={"count": 1})
    assert picked.status_code == 200, picked.text
    messages = picked.json()["messages"]
    assert messages[-1]["meta"]["card"] == "confirm"
    assert messages[-1]["seq"] > max(m["seq"] for m in messages if m["role"] == "user")


@pytest.mark.asyncio
async def test_auto_settings_do_not_add_chat_but_keep_count_confirmation_boundary(auth_client):
    from app.models.guided_outline import GuidedOutlineMessage
    from app.services.guided_outline_common import last_minutes_change_seq

    draft_id, _ = await _seed_committable_draft()
    path = f"/api/v1/outlines/guided/{draft_id}"
    minutes = await auth_client.post(f"{path}/minutes?silent=true", json={"daily_minutes": 20})
    assert minutes.status_code == 200, minutes.text
    result = minutes.json()
    assert result["draft"]["initial_question_count"] is None
    assert result["messages"][-1]["meta"]["card"] == "question_count_pick"
    assert not any(m["role"] == "user" or (m["meta"] or {}).get("hidden") for m in result["messages"])
    prefs = {"style_tags": ["多举例子"], "style_note": None, "general_notes": []}
    changed = await auth_client.post(f"{path}/preferences?silent=true", json=prefs)
    assert changed.status_code == 200, changed.text
    assert changed.json()["draft"]["preferences"]["style_tags"] == ["多举例子"]
    assert changed.json()["draft"]["preferences_acknowledged"] is True
    assert [(m["id"], m["content"], m["meta"]) for m in changed.json()["messages"]] == [
        (m["id"], m["content"], m["meta"]) for m in result["messages"]
    ]
    async with async_session_factory() as db:
        messages = list(
            (await db.scalars(select(GuidedOutlineMessage).where(GuidedOutlineMessage.draft_id == draft_id))).all()
        )
        assert last_minutes_change_seq(messages) > 0
        assert len(messages) == 1 and messages[0].meta["hidden"] is True
