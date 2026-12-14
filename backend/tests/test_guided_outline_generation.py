"""AI 引导式创建 — 后台生成任务测试(AI 调用全部打桩, 无真实模型调用)。

覆盖: 骨架落地 + 逐章 KP 渐进生成 + 完成消息、陈旧 revision 写入 no-op、
服务重启恢复(recover_stale_generation)、单章重试只重发失败章。
"""

import asyncio
from uuid import UUID

import pytest
import pytest_asyncio
from app.core.database import async_session_factory, engine
from app.models.generation import GenerationOperation
from app.models.guided_outline import GuidedOutlineDraft, GuidedOutlineMessage
from app.models.user import User
from app.services import guided_outline_generation as gen
from app.services import outline_service
from app.services.guided_outline_common import append_message
from app.services.guided_outline_service import recover_stale_generation
from sqlalchemy import delete, select

_DOMAIN = "生成测试围棋"


@pytest_asyncio.fixture(autouse=True)
async def _dispose_pool():
    yield
    await engine.dispose()


async def _drain_background_tasks():
    """取消并等待全部后台任务收尾, 防止僵尸会话把旧事件循环的连接还进新池。

    必须与任务同事件循环执行(teardown 阶段); 跨 loop cancel/gather 无效。
    """
    tasks = [t for s in list(gen._guided_draft_tasks.values()) for t in s]
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    gen._guided_draft_tasks.clear()


async def _purge_drafts():
    async with async_session_factory() as db:
        alice = (await db.execute(select(User).where(User.username == "alice"))).scalar_one()
        await db.execute(delete(GuidedOutlineDraft).where(GuidedOutlineDraft.user_id == alice.id))
        await db.commit()


@pytest_asyncio.fixture(autouse=True)
async def _clean_drafts(monkeypatch):
    from unittest.mock import AsyncMock

    monkeypatch.setattr("app.services.guided_outline_agent.run_memo_round", AsyncMock())
    # DB 清理只在 setup 做: teardown 里访问 DB 可能晚于 engine.dispose(),
    # 会把旧事件循环的连接还进新池, 污染下一个测试(cross-loop Future 错误)
    await _purge_drafts()
    yield
    await _drain_background_tasks()


async def _seed_draft(**overrides) -> tuple[UUID, UUID]:
    defaults = {
        "status": "active",
        "domain": _DOMAIN,
        "depth_type": "fundamental",
        "generation_status": "idle",
        "revision": 0,
    }
    defaults.update(overrides)
    async with async_session_factory() as db:
        alice = (await db.execute(select(User).where(User.username == "alice"))).scalar_one()
        draft = GuidedOutlineDraft(user_id=alice.id, **defaults)
        db.add(draft)
        await db.commit()
        return draft.id, alice.id


async def _load(draft_id: UUID) -> GuidedOutlineDraft:
    async with async_session_factory() as db:
        return (await db.execute(select(GuidedOutlineDraft).where(GuidedOutlineDraft.id == draft_id))).scalar_one()


async def _messages(draft_id: UUID) -> list[GuidedOutlineMessage]:
    async with async_session_factory() as db:
        return list(
            (
                await db.execute(
                    select(GuidedOutlineMessage)
                    .where(GuidedOutlineMessage.draft_id == draft_id)
                    .order_by(GuidedOutlineMessage.seq)
                )
            )
            .scalars()
            .all()
        )


async def _wait_until(predicate, timeout: float = 10.0) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if await predicate():
            return True
        await asyncio.sleep(0.05)
    return False


def _stub_generation(monkeypatch, chapters=2, fail_chapter: int | None = None, kp_refs: list | None = None):
    """打桩骨架与逐章 KP 生成; 返回每章 KP 调用计数。

    calls 附带字符串键(不与章节 int 键冲突):
    - skeleton_contexts / chapter_contexts: 各次调用收到的 learner_context
    - skeleton_file_contexts / chapter_file_contexts: 各次调用收到的 file_context
    - skeleton_depths / chapter_depths: 各次调用收到的 depth_context(富化文本)
    kp_refs: 非 None 时每个 KP 返回该 references 原始列表(测规范化落库)。
    """
    calls: dict = {}

    async def fake_skeleton(
        db,
        user_id,
        domain,
        depth_context,
        enable_search=False,
        learner_context="",
        file_context="",
        material_draft_id=None,
    ):
        calls.setdefault("skeleton_contexts", []).append(learner_context)
        calls.setdefault("skeleton_file_contexts", []).append(file_context)
        calls.setdefault("skeleton_depths", []).append(depth_context)
        return [{"title": f"第{i + 1}章", "description": f"描述{i + 1}", "children": []} for i in range(chapters)]

    async def fake_chapter_kps(
        db,
        user_id,
        domain,
        depth_context,
        chapters_json,
        chapter_index,
        learner_context="",
        file_context="",
        material_draft_id=None,
    ):
        calls.setdefault("chapter_contexts", []).append(learner_context)
        calls.setdefault("chapter_file_contexts", []).append(file_context)
        calls.setdefault("chapter_depths", []).append(depth_context)
        calls[chapter_index] = calls.get(chapter_index, 0) + 1
        if fail_chapter is not None and chapter_index == fail_chapter and calls[chapter_index] == 1:
            msg = "打桩失败"
            raise RuntimeError(msg)
        return [
            {
                "title": f"知识点{chapter_index}-{j}",
                "description": "d",
                "order_index": j,
                "question_context": {"core_concepts": [], "key_terms": [], "common_misconceptions": []},
                "references": list(kp_refs) if kp_refs is not None else [],
            }
            for j in range(2)
        ]

    monkeypatch.setattr(outline_service, "generate_outline_skeleton", fake_skeleton)
    monkeypatch.setattr(outline_service, "generate_chapter_kps", fake_chapter_kps)
    return calls


@pytest.mark.asyncio
async def test_full_generation_flow(monkeypatch):
    calls = _stub_generation(monkeypatch, chapters=2)
    draft_id, user_id = await _seed_draft()

    assert await gen.start_outline_generation(draft_id, user_id) is True

    async def automatically_completed():
        current = await _load(draft_id)
        assert current.generation_status != "awaiting_confirmation"
        return current.generation_status == "completed"

    ok = await _wait_until(automatically_completed)
    assert ok, "生成未在超时内自动完成"

    draft = await _load(draft_id)
    assert draft.revision == 1
    chapters = draft.chapters_json
    assert len(chapters) == 2
    assert all(ch["kp_status"] == "completed" for ch in chapters)
    assert all(len(ch["knowledge_points"]) == 2 for ch in chapters)
    # 内联 KP 带 uuid 字符串 id 与默认 focus/user_note
    kp = chapters[0]["knowledge_points"][0]
    assert UUID(kp["id"]) and kp["focus"] is None and kp["user_note"] is None
    assert calls[0] == 1 and calls[1] == 1

    msgs = await _messages(draft_id)
    cards = [m for m in msgs if m.meta and m.meta.get("card") == "outline"]
    assert len(cards) == 1 and "章节结构" in cards[0].content
    assert "正在生成知识点" in cards[0].content
    assert "确认" not in cards[0].content
    assert any("全部" in m.content and "生成完毕" in m.content for m in msgs)


@pytest.mark.asyncio
async def test_free_skeleton_and_all_chapter_reservations_commit_before_model_calls(monkeypatch):
    _stub_generation(monkeypatch, chapters=3)
    original = outline_service.generate_chapter_kps
    entered = asyncio.Event()
    resume = asyncio.Event()

    async def paused_chapter(*args, **kwargs):
        entered.set()
        await resume.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(outline_service, "generate_chapter_kps", paused_chapter)
    draft_id, user_id = await _seed_draft()
    await gen.start_outline_generation(draft_id, user_id)
    await asyncio.wait_for(entered.wait(), timeout=10)
    draft = await _load(draft_id)
    assert draft.generation_status == "generating"
    assert all(c["kp_status"] in ("queued", "processing") for c in draft.chapters_json)
    async with async_session_factory() as db:
        operations = list(
            (
                await db.scalars(
                    select(GenerationOperation).where(
                        GenerationOperation.user_id == user_id,
                        GenerationOperation.context_json["draft_id"].as_string() == str(draft_id),
                    )
                )
            ).all()
        )
        assert len(operations) == 4
        assert [op.status for op in operations if op.feature == "outline_skeleton"] == ["settled"]
        assert all(op.status == "reserved" for op in operations if op.feature == "outline_generation")
    resume.set()
    assert await _wait_until(lambda: _wait_status(draft_id, "completed"))


async def _wait_status(draft_id: UUID, status: str) -> bool:
    draft = await _load(draft_id)
    if draft.generation_status == "awaiting_confirmation" and status != "awaiting_confirmation":
        await gen.retry_chapter_generation(draft.id, draft.user_id)
        return False
    return draft.generation_status == status


@pytest.mark.asyncio
async def test_chapter_failure_marks_failed_then_retry(monkeypatch):
    calls = _stub_generation(monkeypatch, chapters=2, fail_chapter=1)
    original = outline_service.generate_chapter_kps
    release_success = asyncio.Event()

    async def paused_chapter(*args, **kwargs):
        if args[5] == 0:
            await release_success.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(outline_service, "generate_chapter_kps", paused_chapter)
    draft_id, user_id = await _seed_draft()

    await gen.start_outline_generation(draft_id, user_id)

    async def failed_chapter_visible():
        draft = await _load(draft_id)
        if draft.generation_status == "awaiting_confirmation":
            await gen.retry_chapter_generation(draft.id, draft.user_id)
        return bool(draft.chapters_json and draft.chapters_json[1]["kp_status"] == "failed")

    assert await _wait_until(failed_chapter_visible)
    # 一个章节失败时，另一章仍在生成；批次不可提前进入终态。
    assert (await _load(draft_id)).generation_status == "generating"
    release_success.set()
    assert await _wait_until(lambda: _wait_status(draft_id, "failed"))
    draft = await _load(draft_id)
    assert draft.chapters_json[0]["kp_status"] == "completed"
    assert draft.chapters_json[1]["kp_status"] == "failed"
    good_kp_ids = [kp["id"] for kp in draft.chapters_json[0]["knowledge_points"]]

    # 单章重试: 只重发失败章, 成功章的 KP 原样保留
    assert await gen.retry_chapter_generation(draft_id, user_id, chapter_index=1) is True
    assert await _wait_until(lambda: _wait_status(draft_id, "completed"))
    draft = await _load(draft_id)
    assert draft.chapters_json[1]["kp_status"] == "completed"
    assert [kp["id"] for kp in draft.chapters_json[0]["knowledge_points"]] == good_kp_ids
    assert calls[1] == 2 and calls[0] == 1


@pytest.mark.asyncio
async def test_retry_requeues_orphaned_processing_chapters(monkeypatch):
    """回归(生产 2026-10-15): 逐章连点重试, 后一次 retry 的 cancel_draft_tasks
    取消前一次在途任务, 被取消章停留在 processing 成孤儿 — 旧逻辑只重置目标章、
    只派发 pending 章, 孤儿章永不再被派发, 前端 spinner 不灭。现在 retry 把所有
    processing 孤儿一并重排队。
    """
    calls = _stub_generation(monkeypatch, chapters=3)
    chapters = [
        {"title": "第1章", "description": "d1", "kp_status": "processing", "kp_error": None, "knowledge_points": []},
        {"title": "第2章", "description": "d2", "kp_status": "failed", "kp_error": "boom", "knowledge_points": []},
        {
            "title": "第3章",
            "description": "d3",
            "kp_status": "completed",
            "kp_error": None,
            "knowledge_points": [
                {
                    "id": "fixed-kp-id",
                    "title": "kp",
                    "description": "d",
                    "order_index": 0,
                    "question_context": {},
                    "focus": None,
                    "user_note": None,
                }
            ],
        },
    ]
    draft_id, user_id = await _seed_draft(generation_status="failed", chapters_json=chapters, revision=1)

    # 恢复先以持久化任务锁确认 processing 已无执行者，再标为 failed。
    async with async_session_factory() as db:
        stored = await db.get(GuidedOutlineDraft, draft_id)
        await recover_stale_generation(db, stored)
        await db.commit()
    assert await gen.retry_chapter_generation(draft_id, user_id) is True
    assert await _wait_until(lambda: _wait_status(draft_id, "completed"))

    draft = await _load(draft_id)
    assert [ch["kp_status"] for ch in draft.chapters_json] == ["completed"] * 3
    # 孤儿章 0 与目标章 1 一并重发; 已完成章 2 不动
    assert calls[0] == 1 and calls[1] == 1 and 2 not in calls
    assert draft.chapters_json[2]["knowledge_points"] == chapters[2]["knowledge_points"]


@pytest.mark.asyncio
async def test_stale_revision_worker_noop(monkeypatch):
    _stub_generation(monkeypatch)
    draft_id, user_id = await _seed_draft(revision=5)

    # 持旧 revision 的骨架 worker 直接放弃, 不写任何数据
    from app.services.chapter_tasks import skeleton_key
    from app.services.generation_jobs import generation_jobs

    async with async_session_factory() as db:
        await generation_jobs.reserve(
            db, user_id, "outline_skeleton", skeleton_key(draft_id, 4), context={"draft_id": str(draft_id)}
        )
        await db.commit()
    await gen._skeleton_worker(draft_id, user_id, revision=4)
    draft = await _load(draft_id)
    assert draft.chapters_json is None
    assert draft.generation_status == "idle"
    assert await _messages(draft_id) == []


@pytest.mark.asyncio
async def test_recover_stale_generation():
    chapters = [{"title": "t", "description": "d", "kp_status": "processing", "kp_error": None, "knowledge_points": []}]
    draft_id, _ = await _seed_draft(generation_status="generating", chapters_json=chapters, revision=1)
    async with async_session_factory() as db:
        draft = (await db.execute(select(GuidedOutlineDraft).where(GuidedOutlineDraft.id == draft_id))).scalar_one()
        assert await recover_stale_generation(db, draft) is True
        await db.commit()

    draft = await _load(draft_id)
    assert draft.generation_status == "failed"
    assert draft.chapters_json[0]["kp_status"] == "failed"
    assert "服务重启" in draft.chapters_json[0]["kp_error"]

    # 幂等: 再次恢复无变化
    async with async_session_factory() as db:
        draft = (await db.execute(select(GuidedOutlineDraft).where(GuidedOutlineDraft.id == draft_id))).scalar_one()
        assert await recover_stale_generation(db, draft) is False


@pytest.mark.asyncio
async def test_recover_heals_orphaned_processing_when_failed():
    """回归(生产 2026-10-15): 整体状态已落 failed 但仍有章节卡在 processing
    (retry 取消在途任务的孤儿) — 旧逻辑只在 generating/revising 时清扫, 孤儿
    永久卡死且无重试按钮。现在轮询 bundle 触发的 recover 直接标 failed 自愈。
    """
    chapters = [
        {"title": "t1", "description": "d", "kp_status": "processing", "kp_error": None, "knowledge_points": []},
        {"title": "t2", "description": "d", "kp_status": "failed", "kp_error": "boom", "knowledge_points": []},
    ]
    draft_id, _ = await _seed_draft(generation_status="failed", chapters_json=chapters, revision=1)
    async with async_session_factory() as db:
        draft = (await db.execute(select(GuidedOutlineDraft).where(GuidedOutlineDraft.id == draft_id))).scalar_one()
        assert await recover_stale_generation(db, draft) is True
        await db.commit()

    draft = await _load(draft_id)
    assert draft.generation_status == "failed"
    assert draft.chapters_json[0]["kp_status"] == "failed"
    # 非重启场景, 文案区分; 已 failed 章的错误原样保留
    assert "中断" in draft.chapters_json[0]["kp_error"]
    assert "服务重启" not in draft.chapters_json[0]["kp_error"]
    assert draft.chapters_json[1]["kp_error"] == "boom"

    # 幂等: 再次恢复无变化
    async with async_session_factory() as db:
        draft = (await db.execute(select(GuidedOutlineDraft).where(GuidedOutlineDraft.id == draft_id))).scalar_one()
        assert await recover_stale_generation(db, draft) is False


@pytest.mark.asyncio
async def test_start_generation_without_depth_noop():
    draft_id, user_id = await _seed_draft(depth_type=None)
    assert await gen.start_outline_generation(draft_id, user_id) is False
    draft = await _load(draft_id)
    assert draft.generation_status == "idle" and draft.revision == 0


@pytest.mark.asyncio
async def test_revision_all_kept_lands_completed(monkeypatch):
    """修订后章节全部保留(changed=0): 无 KP worker 派发, 状态必须直接落 completed。

    回归: 此前会悬在 "generating", 被轮询的 recover_stale_generation 误判为
    "服务重启中断" 而标 failed(用户看到无解释的红字"生成失败")。
    """
    from types import SimpleNamespace

    chapters = [
        {
            "title": "入门规则",
            "description": "棋具与基本规则",
            "kp_status": "completed",
            "kp_error": None,
            "knowledge_points": [{"id": "kp1"}],
        }
    ]
    draft_id, user_id = await _seed_draft(generation_status="revising", chapters_json=chapters, revision=1)

    async def fake_revision_json(**kwargs):
        return SimpleNamespace(chapters=[SimpleNamespace(title="入门规则", description="棋具与基本规则")])

    monkeypatch.setattr(gen, "resolve_and_call_ai_json", fake_revision_json)

    from app.services.chapter_tasks import revision_key
    from app.services.generation_jobs import generation_jobs

    async with async_session_factory() as db:
        await generation_jobs.reserve(
            db, user_id, "outline_revision", revision_key(draft_id, 1), context={"draft_id": str(draft_id)}
        )
        await db.commit()
    await gen._revision_worker(draft_id, user_id, "只保留第一章", revision_before=1)

    draft = await _load(draft_id)
    assert draft.generation_status == "completed"
    assert draft.revision == 2
    assert len(draft.chapters_json) == 1
    assert draft.chapters_json[0]["kp_status"] == "completed"
    assert len(draft.chapters_json[0]["knowledge_points"]) == 1
    msgs = await _messages(draft_id)
    done = [m for m in msgs if "我按你的想法调整了章节结构" in m.content]
    assert len(done) == 1
    # changed=0 时不再宣称"知识点正在重新生成"(没有东西在生成)
    assert "重新生成" not in done[0].content
    # 未到过确认阶段: 修订不得凭空锚定确认卡
    assert not [m for m in msgs if (m.meta or {}).get("card") == "confirm"]
    assert not gen.has_live_tasks(draft_id)


@pytest.mark.asyncio
async def test_revision_reanchors_confirm_card_at_confirm_stage(monkeypatch):
    """已到确认阶段后的修订: 确认卡重新锚定到时间线底部(旧实例由前端折叠为存根),
    用户无需上滑找旧卡点「确认创建」。"""
    from types import SimpleNamespace

    chapters = [
        {
            "title": "第一章",
            "description": "d1",
            "kp_status": "completed",
            "kp_error": None,
            "knowledge_points": [{"id": "kp1"}],
        },
        {
            "title": "第二章",
            "description": "d2",
            "kp_status": "completed",
            "kp_error": None,
            "knowledge_points": [{"id": "kp2"}],
        },
    ]
    draft_id, user_id = await _seed_draft(
        generation_status="completed", chapters_json=chapters, revision=1, daily_minutes=15, initial_question_count=2
    )

    # 模拟用户已到确认阶段: 时间线里已有确认卡锚点
    async with async_session_factory() as db:
        draft = (await db.execute(select(GuidedOutlineDraft).where(GuidedOutlineDraft.id == draft_id))).scalar_one()
        await append_message(db, draft, "ai", "都齐了!", meta={"card": "confirm"})
        await db.commit()

    async def fake_revision_json(**kwargs):
        return SimpleNamespace(chapters=[SimpleNamespace(title="第一章", description="d1")])

    monkeypatch.setattr(gen, "resolve_and_call_ai_json", fake_revision_json)

    from app.services.chapter_tasks import revision_key
    from app.services.generation_jobs import generation_jobs

    async with async_session_factory() as db:
        await generation_jobs.reserve(
            db, user_id, "outline_revision", revision_key(draft_id, 1), context={"draft_id": str(draft_id)}
        )
        await db.commit()
    await gen._revision_worker(draft_id, user_id, "只学第一章", revision_before=1)

    draft = await _load(draft_id)
    assert draft.generation_status == "completed"
    assert len(draft.chapters_json) == 1

    msgs = await _messages(draft_id)
    cards = [m for m in msgs if m.meta and m.meta.get("card")]
    # 锚点顺序: 旧确认卡 → 修订完成大纲卡 → 新确认卡(底部)
    assert [c.meta["card"] for c in cards] == ["confirm", "outline", "confirm"]


@pytest.mark.asyncio
async def test_recover_self_heals_all_completed_non_completed_status():
    """终态自愈: 章节全部 completed 而整体状态停在 failed → 轮询时重算为 completed。"""
    chapters = [{"title": "t", "description": "d", "kp_status": "completed", "kp_error": None, "knowledge_points": []}]
    draft_id, _ = await _seed_draft(generation_status="failed", chapters_json=chapters, revision=2)
    async with async_session_factory() as db:
        draft = (await db.execute(select(GuidedOutlineDraft).where(GuidedOutlineDraft.id == draft_id))).scalar_one()
        assert await recover_stale_generation(db, draft) is True
        await db.commit()

    draft = await _load(draft_id)
    assert draft.generation_status == "completed"


@pytest.mark.asyncio
async def test_learner_context_threaded(monkeypatch):
    """学习者上下文块(AI 备注 + 风格偏好)穿线到骨架与每个章节 KP 调用。"""
    calls = _stub_generation(monkeypatch, chapters=2)
    draft_id, user_id = await _seed_draft(
        preferences_json={"style_tags": ["多举例子"], "style_note": None, "general_notes": []},
        ai_notes_json=["内容必须以帆软 Dora 官方帮助文档为准", "用户有 FineReport 使用经验"],
    )

    assert await gen.start_outline_generation(draft_id, user_id) is True
    assert await _wait_until(lambda: _wait_status(draft_id, "completed"))

    # 骨架与两章各收到同一份块, 含备注原文与风格标签
    contexts = calls["skeleton_contexts"] + calls["chapter_contexts"]
    assert len(contexts) == 3
    for ctx in contexts:
        assert "<learner_context>" in ctx
        assert "帆软 Dora 官方帮助文档" in ctx
        assert "FineReport" in ctx
        assert "多举例子" in ctx


@pytest.mark.asyncio
async def test_learner_context_empty_neutral(monkeypatch):
    """无偏好无备注时上下文块为空串(prompt 与旧行为逐字节一致)。"""
    calls = _stub_generation(monkeypatch, chapters=1)
    draft_id, user_id = await _seed_draft()

    assert await gen.start_outline_generation(draft_id, user_id) is True
    assert await _wait_until(lambda: _wait_status(draft_id, "completed"))
    assert calls["skeleton_contexts"] == [""]
    assert calls["chapter_contexts"] == [""]
    assert calls["skeleton_file_contexts"] == [""]
    assert calls["chapter_file_contexts"] == [""]


@pytest.mark.asyncio
async def test_depth_context_threaded(monkeypatch):
    """所选深度档位的富化文本(label+description+duration)穿线到骨架与每个章节 KP 调用。"""
    calls = _stub_generation(monkeypatch, chapters=2)
    options = [
        {
            "depth_type": "exam_sprint",
            "label": "考点速通",
            "description": "只背高频考点",
            "estimated_duration": "2-3 周",
        },
        {
            "depth_type": "systematic",
            "label": "系统复习",
            "description": "全面过一遍",
            "estimated_duration": "2-3 个月",
        },
        {"depth_type": "deep_mastery", "label": "深度掌握", "description": "原理级理解", "estimated_duration": "半年"},
    ]
    draft_id, user_id = await _seed_draft(depth_type="exam_sprint", depth_options_json=options)

    assert await gen.start_outline_generation(draft_id, user_id) is True
    assert await _wait_until(lambda: _wait_status(draft_id, "completed"))

    expected = "「考点速通」(exam_sprint): 只背高频考点, 预计学习时长 2-3 周"
    depths = calls["skeleton_depths"] + calls["chapter_depths"]
    assert len(depths) == 3
    assert depths == [expected] * 3


@pytest.mark.asyncio
async def test_depth_context_falls_back_to_bare_slug(monkeypatch):
    """无选项缓存(存量数据形状)时退化为裸 slug 注入 — 与旧行为零回归。"""
    calls = _stub_generation(monkeypatch, chapters=1)
    draft_id, user_id = await _seed_draft(depth_type="fundamental", depth_options_json=None)

    assert await gen.start_outline_generation(draft_id, user_id) is True
    assert await _wait_until(lambda: _wait_status(draft_id, "completed"))
    assert calls["skeleton_depths"] == ["fundamental"]
    assert calls["chapter_depths"] == ["fundamental"]


@pytest.mark.asyncio
async def test_unconfirmed_file_is_not_future_learning_context(monkeypatch):
    """临时附件未确认入库时，不自动约束知识点生成。"""
    from app.models.guided_outline import GuidedDraftFile

    calls = _stub_generation(monkeypatch, chapters=2)
    draft_id, user_id = await _seed_draft()
    async with async_session_factory() as db:
        db.add(
            GuidedDraftFile(
                draft_id=draft_id,
                user_id=user_id,
                filename="考纲.pdf",
                file_type="pdf",
                size_bytes=10,
                status="ready",
                char_count=100,
                digest="**文档定位**\nFP&A 考纲。",
                digest_summary="FP&A 考纲",
            )
        )
        await db.commit()

    assert await gen.start_outline_generation(draft_id, user_id) is True
    assert await _wait_until(lambda: _wait_status(draft_id, "completed"))

    contexts = calls["skeleton_file_contexts"] + calls["chapter_file_contexts"]
    assert len(contexts) == 3
    assert contexts == ["", "", ""]


@pytest.mark.asyncio
async def test_generated_references_normalized(monkeypatch):
    """生成期 references 落库前统一规范化: scheme/去重/cap/截断, 空则不写键。"""
    junk_refs = [
        {"url": "https://docs.example.com/dora/dataset", "note": "官方数据集文档"},
        {"url": "ftp://bad.example.com/x", "note": "非 http 丢弃"},
        {"url": "https://docs.example.com/dora/dataset", "note": "重复 url 去重(首个生效)"},
        "不是字典的垃圾",
        {"url": "https://a.example.com/1", "note": "n1"},
        {"url": "https://a.example.com/2", "note": "n2"},
        {"url": "https://a.example.com/3", "note": "n3"},
        {"url": "https://a.example.com/4", "note": "n4"},
        {"url": "https://a.example.com/5", "note": "超上限被截掉"},
        {"url": "https://a.example.com/6", "note": "长" * 300},
    ]
    _stub_generation(monkeypatch, chapters=1, kp_refs=junk_refs)
    draft_id, user_id = await _seed_draft()

    assert await gen.start_outline_generation(draft_id, user_id) is True
    assert await _wait_until(lambda: _wait_status(draft_id, "completed"))

    draft = await _load(draft_id)
    for kp in draft.chapters_json[0]["knowledge_points"]:
        refs = kp["references"]
        assert len(refs) <= 5
        urls = [r["url"] for r in refs]
        assert urls[0] == "https://docs.example.com/dora/dataset"
        assert len(set(urls)) == len(urls)  # 去重
        assert all(u.startswith(("http://", "https://")) for u in urls)
        assert all(isinstance(r.get("note"), str | None) or r.get("note") is None for r in refs)
        assert all(len(r["note"] or "") <= 200 for r in refs)


@pytest.mark.asyncio
async def test_no_references_key_when_empty(monkeypatch):
    """模型未附 references 时内联 KP 不写该键(与旧草稿形状逐字节兼容)。"""
    _stub_generation(monkeypatch, chapters=1, kp_refs=[])
    draft_id, user_id = await _seed_draft()

    assert await gen.start_outline_generation(draft_id, user_id) is True
    assert await _wait_until(lambda: _wait_status(draft_id, "completed"))

    draft = await _load(draft_id)
    for kp in draft.chapters_json[0]["knowledge_points"]:
        assert "references" not in kp
