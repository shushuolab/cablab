"""内容管理回归：记忆保护、软移除、每日预约与完整音频入库。"""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
import pytest_asyncio
from app.core.clock import local_date_of, now
from app.core.database import async_session_factory, engine
from app.models.easy_lesson import EasyLesson
from app.models.knowledge_point import KnowledgePoint
from app.models.learning import KpMemoryState
from app.models.lesson_reservation import LessonReservation
from app.models.lesson_schedule import LessonScheduleRun
from app.models.outline import Outline
from app.models.session import Session
from app.models.user import User
from app.schemas.lesson_schedule import LessonScheduleRequest
from app.schemas.outline_edit import DeleteKnowledgePoints, SaveKnowledgePointTool
from app.services import lesson_schedule, outline_edit
from app.services.easy_lesson_service import list_listened_lessons
from app.services.learning import ensure_spec
from fastapi import HTTPException
from sqlalchemy import delete, select


def test_daily_timezone_and_dst():
    at = datetime(2026, 10, 28, 12, tzinfo=UTC)
    assert lesson_schedule.next_occurrence("20:00", "Asia/Shanghai", at) == at + timedelta(days=1)
    at = datetime(2026, 10, 31, 14, tzinfo=UTC)
    assert lesson_schedule.next_occurrence("09:00", "America/New_York", at) == datetime(2026, 11, 1, 14, tzinfo=UTC)


@pytest.mark.parametrize("field,value", [("local_time", "24:00"), ("local_time", "9:00"), ("timezone", "Invalid/Zone")])
def test_invalid_schedule(field, value):
    with pytest.raises(ValueError):
        LessonScheduleRequest(**{"local_time": "20:00", "timezone": "Asia/Shanghai", field: value})


@pytest_asyncio.fixture
async def data():
    uid, oid = uuid4(), uuid4()
    async with async_session_factory() as db:
        user = User(
            password_hash="disabled-test-account", id=uid, username=f"controls_{uid.hex[:12]}", nickname="内容管理测试"
        )
        db.add(user)
        await db.flush()
        outline = Outline(
            id=oid,
            user_id=uid,
            domain="日常英语",
            depth_type="fundamental",
            chapters_json=[{"title": "点餐", "description": "", "children": []}],
        )
        db.add(outline)
        await db.flush()
        kps = [
            KnowledgePoint(
                id=uuid4(),
                outline_id=oid,
                chapter_index=0,
                order_index=i,
                title=f"表达{i}",
                description="礼貌点餐",
                question_context={},
            )
            for i in range(3)
        ]
        db.add_all(kps)
        await db.flush()

        await db.commit()
        yield db, user, outline, kps
        await db.rollback()
        # outline_edit.chat 内部显式 commit (用户消息先落库), 仅靠 rollback 清不掉;
        # 显式删除兜底, 顺序按 FK 依赖: 子表在前
        from app.models.outline_edit import OutlineEdit

        await db.execute(delete(OutlineEdit).where(OutlineEdit.outline_id == oid))
        await db.execute(delete(LessonReservation).where(LessonReservation.user_id == uid))
        await db.execute(delete(EasyLesson).where(EasyLesson.user_id == uid))
        await db.execute(delete(Session).where(Session.user_id == uid))
        await db.execute(delete(KnowledgePoint).where(KnowledgePoint.outline_id == oid))
        await db.execute(delete(Outline).where(Outline.id == oid))
        await db.execute(delete(User).where(User.id == uid))
        await db.commit()
    await engine.dispose()


@pytest.mark.asyncio
async def test_rename_preserves_spec_memory_soft_remove_restore_and_idempotency(data):
    db, user, outline, kps = data
    old = await ensure_spec(db, kps[0], outline.depth_type)
    memory = KpMemoryState(
        user_id=user.id,
        kp_id=kps[0].id,
        spec_version=old.version,
        algorithm_version="original",
        card={"saved": 20},
        evidence={},
        stage="stable",
    )
    db.add(memory)
    edit = await outline_edit.get_edit(db, outline)
    chapters = outline_edit.current_chapters(outline, kps)
    chapters[0]["knowledge_points"][0]["title"] = "礼貌地点餐"
    chapters[0]["knowledge_points"].pop()
    edit.chapters, edit.messages = chapters, [{"role": "ai", "content": "调整"}]
    await outline_edit.commit(db, outline, edit, 0, 0)
    assert kps[2].removed_at is not None
    assert (await ensure_spec(db, kps[0], outline.depth_type)).version == old.version
    await db.refresh(memory)
    assert memory.stage == "stable" and memory.card == {"saved": 20}
    await outline_edit.commit(db, outline, edit, 0, 0)
    assert outline.revision == 1
    chapters = outline_edit.current_chapters(outline, kps)
    chapters[0]["knowledge_points"].append(outline_edit.kp_data(kps[2]))
    edit.chapters, edit.messages = chapters, [{"role": "ai", "content": "恢复"}]
    await outline_edit.commit(db, outline, edit, edit.revision, edit.base_revision)
    assert kps[2].removed_at is None


@pytest.mark.asyncio
async def test_unfinished_review_blocks_commit(data):
    db, user, outline, kps = data
    session = Session(user_id=user.id, kp_queue=[str(kps[0].id)], status="in_progress", type="review")
    db.add(session)
    await db.flush()
    edit = await outline_edit.get_edit(db, outline)
    with pytest.raises(HTTPException) as error:
        await outline_edit.commit(db, outline, edit, 0, 0)
    assert error.value.status_code == 409 and error.value.detail["session_id"] == str(session.id)


@pytest.mark.asyncio
async def test_only_pending_reservations_cancelled(data):
    db, user, outline, kps = data
    reservations = [
        LessonReservation(
            user_id=user.id,
            outline_id=outline.id,
            kp_id=kps[2].id,
            scheduled_at=now() + timedelta(hours=1),
            start_generation_at=now(),
            duration_minutes=15,
            status=status,
        )
        for status in ["pending", "generating"]
    ]
    db.add_all(reservations)
    edit = await outline_edit.get_edit(db, outline)
    chapters = outline_edit.current_chapters(outline, kps)
    chapters[0]["knowledge_points"].pop()
    edit.chapters, edit.messages = chapters, [{"role": "ai", "content": "调整"}]
    await outline_edit.commit(db, outline, edit, 0, 0)
    assert [r.status for r in reservations] == ["cancelled", "generating"]


@pytest.mark.asyncio
async def test_library_includes_unplayed_and_has_no_memory_side_effect(data):
    db, user, outline, kps = data
    for i, status in enumerate(["ready", "ready", "preparing", "failed"]):
        db.add(
            EasyLesson(
                user_id=user.id,
                outline_id=outline.id,
                kp_id=kps[0].id,
                status=status,
                audio_completed_at=now() if status == "ready" else None,
                listened_at=now() if i == 1 else None,
                lesson_date=local_date_of(now()) - timedelta(days=i),
            )
        )
    await db.flush()
    assert (await list_listened_lessons(db, user.id, library=True))["total"] == 2
    assert (await list_listened_lessons(db, user.id))["total"] == 1
    assert not list((await db.execute(select(KpMemoryState).where(KpMemoryState.user_id == user.id))).scalars())


@pytest.mark.asyncio
async def test_daily_deduplication_paused_target_and_selection(data, monkeypatch):
    db, user, outline, kps = data
    monkeypatch.setattr(lesson_schedule, "_ai_pick_kps", AsyncMock(return_value=([], "")))
    kps[0].removed_at = now()
    rule = await lesson_schedule.save(
        db, user, outline, LessonScheduleRequest(local_time="20:00", timezone="Asia/Shanghai")
    )
    db.add(
        EasyLesson(
            user_id=user.id,
            outline_id=outline.id,
            kp_id=kps[1].id,
            status="ready",
            lesson_date=local_date_of(rule.next_scheduled_at),
        )
    )
    await db.flush()
    assert await lesson_schedule.select_kps(db, rule) == [kps[2].id]
    monkeypatch.setattr(lesson_schedule, "select_kps", AsyncMock(return_value=[kps[2].id]))
    due = now() + timedelta(minutes=5)
    rule.next_scheduled_at = due
    await lesson_schedule.materialize(db, rule, outline)
    rule.next_scheduled_at = due
    await lesson_schedule.materialize(db, rule, outline)
    runs = list((await db.execute(select(LessonScheduleRun).where(LessonScheduleRun.schedule_id == rule.id))).scalars())
    assert len(runs) == 1 and runs[0].reservation_id is not None
    outline.status, rule.next_scheduled_at = "paused", due + timedelta(days=1)
    await lesson_schedule.materialize(db, rule, outline)
    assert rule.last_result == "目标已暂停"


@pytest.mark.asyncio
async def test_edit_agent_only_has_content_tools_and_stages_changes(data, monkeypatch):
    from types import SimpleNamespace

    from app.services.agent_runner import AgentResult

    db, user, outline, kps = data
    edit = await outline_edit.get_edit(db, outline)
    calls = []

    class Runner:
        def __init__(self, **kwargs):
            assert kwargs["stream"] is True
            assert kwargs["request_timeout"] == 90
            assert kwargs["max_turn_retries"] == 1
            self.tools = {}
            self.observe = kwargs["tool_observer"]

        def register_tool(self, name, description, schema, handler):
            self.tools[name] = handler

        async def run(self, **kwargs):
            assert set(self.tools) == {
                "save_knowledge_point",
                "delete_knowledge_points",
                "read_learning_material",
                "offer_final_confirm",
                "get_learning_preferences",
                "save_learning_preferences",
                "read_file_section",
                "get_file_digest",
                "set_daily_minutes",
            }
            params = SaveKnowledgePointTool(id=kps[0].id, title="礼貌点餐")
            result = await self.tools["save_knowledge_point"](params)
            self.observe("save_knowledge_point", params.model_dump(exclude_unset=True), result)
            calls.append(kwargs["messages"])
            return AgentResult(final_text="已调整，保存后生效。")

    async def resolve(*, db, user_id, function_point, temperature):
        assert user_id == user.id and function_point == "guided_outline_chat"
        return SimpleNamespace(client=MagicMock(), model="test", enable_thinking=False, temperature=temperature)

    monkeypatch.setattr(outline_edit, "resolve_ai_call", resolve)
    monkeypatch.setattr(outline_edit, "AgentRunner", Runner)
    monkeypatch.setattr(outline_edit, "register_web_tools", lambda *a, **k: None)
    await outline_edit.chat(db, outline, edit, "把点餐表达改为礼貌点餐", request_id=uuid4())
    assert edit.chapters[0]["knowledge_points"][0]["title"] == "礼貌点餐"
    assert kps[0].title == "表达0" and outline.revision == 0
    # 一回合 revision +2: 用户消息落库 +1 (先提交), AI 回复落库再 +1
    assert edit.revision == 2 and len(edit.messages) == 2 and len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,status", [("timeout", 504), ("agent", 502), ("empty", 502)])
async def test_failed_chat_keeps_user_message_and_discards_staged_changes(data, monkeypatch, failure, status):
    from types import SimpleNamespace

    from app.models.outline_edit import OutlineEdit
    from app.services.agent_runner import AgentError, AgentResult

    db, _user, outline, kps = data
    edit = await outline_edit.get_edit(db, outline)
    original = outline_edit.current_chapters(outline, kps)

    class Runner:
        def __init__(self, **kwargs):
            self.tools = {}

        def register_tool(self, name, description, schema, handler):
            self.tools[name] = handler

        async def run(self, **kwargs):
            # 另一个请求在模型调用期间能看到已落库消息及 pending。
            async with async_session_factory() as reader:
                saved_outline = await outline_edit.owned_outline(reader, outline.id, outline.user_id, lock=True)
                saved_edit = await outline_edit.get_edit(reader, saved_outline)
                fresh = await outline_edit.bundle(reader, saved_outline, saved_edit)
                assert fresh["chat_pending"] is True
                assert fresh["messages"][-1]["content"] == "移除最后一个知识点"
                with pytest.raises(HTTPException) as busy:
                    await outline_edit.commit(reader, saved_outline, saved_edit, 1, 0)
                assert busy.value.status_code == 409
            await self.tools["delete_knowledge_points"](DeleteKnowledgePoints(knowledge_point_ids=[kps[-1].id]))
            if failure == "timeout":
                raise TimeoutError
            if failure == "agent":
                raise AgentError("upstream unavailable")
            return AgentResult(final_text="")

    monkeypatch.setattr(outline_edit, "AgentRunner", Runner)
    monkeypatch.setattr(
        outline_edit,
        "resolve_ai_call",
        AsyncMock(
            return_value=SimpleNamespace(client=MagicMock(), model="test", enable_thinking=False, temperature=0.5)
        ),
    )
    monkeypatch.setattr(outline_edit, "register_web_tools", lambda *a, **k: None)
    with pytest.raises(HTTPException) as failed:
        await outline_edit.chat(db, outline, edit, "移除最后一个知识点", request_id=uuid4())
    assert failed.value.status_code == status
    assert "消息已保留" in failed.value.detail
    await db.refresh(edit)
    assert edit.id not in outline_edit._active_chat_turns
    async with async_session_factory() as reader:
        saved = await reader.get(OutlineEdit, edit.id)
        assert saved.revision == 1
        assert [m["role"] for m in saved.messages] == ["user"]
        assert saved.chapters == original


@pytest.mark.asyncio
async def test_original_creation_and_edit_are_one_guided_timeline_with_frozen_cards(data):
    from app.models.guided_outline import GuidedOutlineDraft
    from app.services.guided_outline_common import append_message, serialize_draft

    db, user, outline, kps = data
    source = GuidedOutlineDraft(
        user_id=user.id,
        status="committed",
        domain=outline.domain,
        depth_type=outline.depth_type,
        committed_outline_id=outline.id,
        daily_minutes=15,
        generation_status="completed",
        chapters_json=outline_edit.current_chapters(outline, kps),
    )
    db.add(source)
    await db.flush()
    await db.refresh(source)
    snapshot = serialize_draft(source).model_dump(mode="json")
    original = await append_message(db, source, "user", "我最初想学的内容")
    await append_message(
        db,
        source,
        "ai",
        "这是创建时的章节",
        {"card": "outline", "draft_snapshot": snapshot, "chapters_snapshot": source.chapters_json},
    )
    await append_message(db, source, "ai", "学习方案已确认", {"card": "confirm", "draft_snapshot": snapshot})
    edit = await outline_edit.get_edit(db, outline)
    before = await outline_edit.bundle(db, outline, edit)
    timeline = before["conversation"]["messages"]
    assert str(original.id) == timeline[0]["id"]
    assert [m["content"] for m in timeline] == ["我最初想学的内容", "这是创建时的章节", "学习方案已确认"]
    assert all(m["meta"]["readonly"] for m in timeline)
    chapters = outline_edit.current_chapters(outline, kps)
    chapters[0]["title"] = "新的章节标题"
    edit.chapters = chapters
    edit.messages = [
        {
            "id": str(uuid4()),
            "role": "ai",
            "content": "这是修改方案",
            "card": "confirm",
            "chapters": chapters,
            "purpose": "edit",
        }
    ]
    during = await outline_edit.bundle(db, outline, edit)
    assert during["conversation"]["messages"][-1]["meta"]["card"] == "confirm"
    assert not during["conversation"]["messages"][-1]["meta"]["readonly"]
    assert during["conversation"]["messages"][1]["meta"]["draft_snapshot"]["chapters"][0]["title"] == "点餐"
    await outline_edit.commit(db, outline, edit, edit.revision, edit.base_revision)
    saved = await outline_edit.bundle(db, outline, edit)
    assert saved["conversation"]["messages"][-2]["meta"]["readonly"]
    assert saved["conversation"]["messages"][-2]["meta"]["draft_snapshot"]["chapters"][0]["title"] == "新的章节标题"
    assert saved["conversation"]["messages"][1]["meta"]["draft_snapshot"]["chapters"][0]["title"] == "点餐"
    assert (await outline_edit.load_messages(db, source.id))[0].content == "我最初想学的内容"
    # 当前 fixture 不提交，原创建记录随事务一起回滚。


@pytest.mark.asyncio
async def test_reply_without_mutating_tool_does_not_push_replacement_card(data, monkeypatch):
    from types import SimpleNamespace

    from app.services.agent_runner import AgentResult

    db, _user, outline, _ = data
    edit = await outline_edit.get_edit(db, outline)

    class Runner:
        def __init__(self, **kwargs):
            pass

        def register_tool(self, *args):
            pass

        async def run(self, **kwargs):
            assert kwargs["messages"][-1]["content"] == "我可以继续在这里聊吗？"
            return AgentResult(final_text="可以，直接告诉我想调整哪些知识点。")

    monkeypatch.setattr(outline_edit, "AgentRunner", Runner)
    monkeypatch.setattr(
        outline_edit,
        "resolve_ai_call",
        AsyncMock(
            return_value=SimpleNamespace(client=MagicMock(), model="test", enable_thinking=False, temperature=0.5)
        ),
    )
    monkeypatch.setattr(outline_edit, "register_web_tools", lambda *a, **k: None)
    await outline_edit.chat(db, outline, edit, "我可以继续在这里聊吗？", request_id=uuid4())
    assert "chapters" not in edit.messages[-1] and "card" not in edit.messages[-1]
    result = await outline_edit.bundle(db, outline, edit)
    assert result["conversation"]["messages"][-1]["content"] == "可以，直接告诉我想调整哪些知识点。"


@pytest.mark.asyncio
async def test_confirmation_tool_reuses_confirmation_card_and_cannot_save(data, monkeypatch):
    from types import SimpleNamespace

    from app.services.agent_runner import AgentResult
    from app.services.dispute_context import NoParams

    db, _user, outline, _ = data
    edit = await outline_edit.get_edit(db, outline)

    class Runner:
        def __init__(self, **kwargs):
            assert kwargs["stream"] is True
            assert kwargs["request_timeout"] == 90
            assert kwargs["max_turn_retries"] == 1
            self.tools = {}

        def register_tool(self, name, description, schema, handler):
            self.tools[name] = handler

        async def run(self, **kwargs):
            assert set(self.tools) == {
                "save_knowledge_point",
                "delete_knowledge_points",
                "read_learning_material",
                "offer_final_confirm",
                "get_learning_preferences",
                "save_learning_preferences",
                "read_file_section",
                "get_file_digest",
                "set_daily_minutes",
            }
            await self.tools["offer_final_confirm"](NoParams())
            return AgentResult(final_text="请确认下面的修改。")

    monkeypatch.setattr(outline_edit, "AgentRunner", Runner)
    monkeypatch.setattr(
        outline_edit,
        "resolve_ai_call",
        AsyncMock(
            return_value=SimpleNamespace(client=MagicMock(), model="test", enable_thinking=False, temperature=0.5)
        ),
    )
    monkeypatch.setattr(outline_edit, "register_web_tools", lambda *a, **k: None)
    await outline_edit.chat(db, outline, edit, "就这样，确认修改", request_id=uuid4())
    assert edit.messages[-1]["card"] == "confirm"
    assert outline.revision == 0


@pytest.mark.asyncio
async def test_resumed_materials_use_original_file_card_contract(data):
    from app.models.guided_outline import GuidedDraftFile

    db, user, outline, _ = data
    material = GuidedDraftFile(
        user_id=user.id,
        outline_id=outline.id,
        filename="原学习材料.txt",
        file_type="txt",
        status="ready",
        digest="原始材料摘要",
    )
    db.add(material)
    await db.flush()
    edit = await outline_edit.get_edit(db, outline)
    result = await outline_edit.bundle(db, outline, edit)
    assert result["conversation"]["draft"]["files"][0]["filename"] == "原学习材料.txt"
    assert result["conversation"]["draft"]["files"][0]["status"] == "ready"


@pytest.mark.asyncio
@pytest.mark.parametrize("status,heard", [("ready", True), ("ready", False), ("failed", False)])
async def test_daily_rotation_excludes_recent_success_even_when_unheard(data, monkeypatch, status, heard):
    db, user, outline, kps = data
    picker = AsyncMock(return_value=([], ""))
    monkeypatch.setattr(lesson_schedule, "_ai_pick_kps", picker)
    rule = await lesson_schedule.save(
        db, user, outline, LessonScheduleRequest(local_time="20:00", timezone="Asia/Shanghai")
    )
    db.add(
        EasyLesson(
            user_id=user.id,
            outline_id=outline.id,
            kp_id=kps[0].id,
            kp_ids=[str(kps[0].id), str(kps[1].id)],
            status=status,
            lesson_date=local_date_of(rule.next_scheduled_at) - timedelta(days=1),
            listened_at=now() - timedelta(hours=1) if heard else None,
        )
    )
    await db.flush()
    selected = await lesson_schedule.select_kps(db, rule)
    assert selected == ([kps[2].id] if status == "ready" else [k.id for k in kps])
    assert "daily_context" in picker.call_args.kwargs


@pytest.mark.asyncio
async def test_daily_rotation_all_covered_selects_oldest_group(data, monkeypatch):
    db, user, outline, kps = data
    monkeypatch.setattr(lesson_schedule, "_ai_pick_kps", AsyncMock(return_value=([], "")))
    rule = await lesson_schedule.save(
        db, user, outline, LessonScheduleRequest(local_time="20:00", timezone="Asia/Shanghai")
    )
    for i, kp in enumerate(kps):
        db.add(
            EasyLesson(
                user_id=user.id,
                outline_id=outline.id,
                kp_id=kp.id,
                status="ready",
                lesson_date=local_date_of(rule.next_scheduled_at) - timedelta(days=i + 1),
            )
        )
    await db.flush()
    assert await lesson_schedule.select_kps(db, rule) == [kps[2].id]


@pytest.mark.asyncio
@pytest.mark.parametrize("after_listening", [False, True])
async def test_daily_rotation_revisit_requires_review_due_after_listening(data, monkeypatch, after_listening):
    from app.models.review_schedule import ReviewSchedule

    db, user, outline, kps = data
    picker = AsyncMock(return_value=([], ""))
    monkeypatch.setattr(lesson_schedule, "_ai_pick_kps", picker)
    rule = await lesson_schedule.save(
        db, user, outline, LessonScheduleRequest(local_time="20:00", timezone="Asia/Shanghai")
    )
    heard = now() - timedelta(hours=3)
    db.add(
        EasyLesson(
            user_id=user.id,
            outline_id=outline.id,
            kp_id=kps[0].id,
            status="ready",
            lesson_date=local_date_of(rule.next_scheduled_at) - timedelta(days=1),
            listened_at=heard,
        )
    )
    db.add(
        ReviewSchedule(
            user_id=user.id,
            outline_id=outline.id,
            kp_id=kps[0].id,
            next_review_at=heard + timedelta(hours=1 if after_listening else -1),
            status="pending",
        )
    )
    await db.flush()
    selected = await lesson_schedule.select_kps(db, rule)
    assert (kps[0].id in selected) is after_listening


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "hours_after,verdict,gave_up,revisit",
    [
        (-1, "ai_incorrect", False, False),
        (1, "ai_incorrect", False, True),
        (1, "gave_up", True, True),
        (1, "ai_correct", False, False),
        (1, "pending", False, False),
    ],
)
async def test_daily_rotation_new_answer_after_listening(data, monkeypatch, hours_after, verdict, gave_up, revisit):
    from app.models.question import Question
    from app.models.response import Response

    db, user, outline, kps = data
    monkeypatch.setattr(lesson_schedule, "_ai_pick_kps", AsyncMock(return_value=([], "")))
    rule = await lesson_schedule.save(
        db, user, outline, LessonScheduleRequest(local_time="20:00", timezone="Asia/Shanghai")
    )
    heard = now() - timedelta(hours=3)
    db.add(
        EasyLesson(
            user_id=user.id,
            outline_id=outline.id,
            kp_id=kps[0].id,
            status="ready",
            lesson_date=local_date_of(rule.next_scheduled_at) - timedelta(days=1),
            listened_at=heard,
        )
    )
    question = Question(outline_id=outline.id, kp_id=kps[0].id, content_json={}, standard_answer="A")
    session = Session(user_id=user.id, kp_queue=[str(kps[0].id)], status="completed")
    db.add_all([question, session])
    await db.flush()
    db.add(
        Response(
            question_id=question.id,
            session_id=session.id,
            user_answer="B",
            final_verdict=verdict,
            is_give_up=gave_up,
            answered_at=heard + timedelta(hours=hours_after),
        )
    )
    await db.flush()
    selected = await lesson_schedule.select_kps(db, rule)
    assert (kps[0].id in selected) is revisit


@pytest.mark.asyncio
async def test_legacy_daily_duration_is_capped_for_new_reservations(data, monkeypatch):
    from app.services.lesson_reservation_service import LessonReservationInvalidError

    db, user, outline, kps = data
    monkeypatch.setattr(lesson_schedule, "select_kps", AsyncMock(return_value=[kps[0].id]))
    with pytest.raises(LessonReservationInvalidError):
        await lesson_schedule.save(
            db, user, outline, LessonScheduleRequest(local_time="20:00", timezone="Asia/Shanghai", duration_minutes=16)
        )
    rule = await lesson_schedule.save(
        db, user, outline, LessonScheduleRequest(local_time="20:00", timezone="Asia/Shanghai", duration_minutes=15)
    )
    rule.duration_minutes = 15
    rule.next_scheduled_at = now() + timedelta(minutes=5)
    await db.flush()
    assert (await lesson_schedule.payload(db, rule))["duration_minutes"] == 15
    await lesson_schedule.materialize(db, rule, outline)
    run = (await db.execute(select(LessonScheduleRun).where(LessonScheduleRun.schedule_id == rule.id))).scalar_one()
    reservation = await db.get(LessonReservation, run.reservation_id)
    assert reservation.duration_minutes == 15


async def _daily_history(
    db, user, outline, kp, rule, at, *, played=False, completed=False, status="ready", source="daily"
):
    lesson = EasyLesson(
        id=uuid4(),
        user_id=user.id,
        outline_id=outline.id,
        kp_id=kp.id,
        status=status,
        lesson_date=local_date_of(at),
        created_at=at,
        audio_completed_at=at if status == "ready" else None,
        playback_started_at=at if played else None,
        listened_at=at if completed else None,
    )
    db.add(lesson)
    await db.flush()
    if source != "instant":
        reservation = LessonReservation(
            id=uuid4(),
            user_id=user.id,
            outline_id=outline.id,
            kp_id=kp.id,
            scheduled_at=at,
            start_generation_at=at,
            duration_minutes=5,
            status=status,
            lesson_id=lesson.id,
        )
        db.add(reservation)
        await db.flush()
        if source == "daily":
            db.add(
                LessonScheduleRun(
                    schedule_id=rule.id, local_date=local_date_of(at), reservation_id=reservation.id, result="已安排"
                )
            )
    await db.flush()
    return lesson


@pytest.mark.asyncio
@pytest.mark.parametrize("visual_status", ["queued", "generating", "failed", "cancelled", "ready"])
async def test_daily_result_waits_for_illustrated_assets(data, visual_status):
    from app.api.v1.lesson_schedules import today_lesson

    db, user, outline, kps = data
    rule = await lesson_schedule.save(
        db,
        user,
        outline,
        LessonScheduleRequest(local_time="20:00", timezone="Asia/Shanghai", presentation_mode="illustrated"),
    )
    lesson = await _daily_history(db, user, outline, kps[0], rule, now())
    lesson.presentation_mode = "illustrated"
    lesson.visual_status = visual_status
    await db.flush()
    result = await today_lesson(outline.id, db, user)
    expected = (
        "ready" if visual_status == "ready" else "failed" if visual_status in {"failed", "cancelled"} else "preparing"
    )
    assert result["status"] == expected
    assert result["lesson_id"] == str(lesson.id)


@pytest.mark.asyncio
async def test_legacy_schedule_update_preserves_illustrated_choice(data):
    db, user, outline, _ = data
    rule = await lesson_schedule.save(
        db,
        user,
        outline,
        LessonScheduleRequest(local_time="20:00", timezone="Asia/Shanghai", presentation_mode="illustrated"),
    )
    await lesson_schedule.save(
        db, user, outline, LessonScheduleRequest(local_time="21:00", timezone="Asia/Shanghai", enabled=False)
    )
    assert rule.presentation_mode == "illustrated"
    assert rule.enabled is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source,status,played,completed,skip",
    [
        ("daily", "ready", False, False, True),
        ("daily", "ready", True, False, False),
        ("daily", "ready", False, True, False),
        ("daily", "failed", False, False, False),
        ("daily", "preparing", False, False, False),
        ("instant", "ready", False, False, False),
        ("once", "ready", False, False, False),
    ],
)
async def test_daily_skips_only_successful_unplayed_daily_history(
    data, monkeypatch, source, status, played, completed, skip
):
    db, user, outline, kps = data
    pick = AsyncMock(return_value=[kps[0].id])
    monkeypatch.setattr(lesson_schedule, "select_kps", pick)
    rule = await lesson_schedule.save(
        db, user, outline, LessonScheduleRequest(local_time="20:00", timezone="Asia/Shanghai")
    )
    await _daily_history(
        db,
        user,
        outline,
        kps[0],
        rule,
        now() - timedelta(days=8),
        source=source,
        status=status,
        played=played,
        completed=completed,
    )
    rule.next_scheduled_at = now() + timedelta(minutes=5)
    await lesson_schedule.materialize(db, rule, outline)
    runs = list(
        (
            await db.execute(
                select(LessonScheduleRun)
                .where(LessonScheduleRun.schedule_id == rule.id)
                .order_by(LessonScheduleRun.local_date.desc())
            )
        ).scalars()
    )
    if skip:
        assert runs[0].reservation_id is None
        assert runs[0].result == lesson_schedule.SKIPPED_UNPLAYED_PREVIOUS
        assert rule.last_result is None
        pick.assert_not_awaited()
    else:
        assert runs[0].result == "已安排"
        assert runs[0].reservation_id is not None
        pick.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "newest_status,newest_played,skip", [("ready", True, False), ("ready", False, True), ("failed", True, True)]
)
async def test_daily_gate_uses_latest_success_and_scopes_target(data, monkeypatch, newest_status, newest_played, skip):
    from types import SimpleNamespace

    db, user, outline, kps = data
    monkeypatch.setattr(lesson_schedule, "select_kps", AsyncMock(return_value=[kps[0].id]))
    rule = await lesson_schedule.save(
        db, user, outline, LessonScheduleRequest(local_time="20:00", timezone="Asia/Shanghai")
    )
    older = await _daily_history(db, user, outline, kps[0], rule, now() - timedelta(days=8))
    newer = await _daily_history(
        db, user, outline, kps[0], rule, now() - timedelta(days=2), status=newest_status, played=newest_played
    )
    # 以成功时间排序，而非创建时间；新失败不遮蔽此前成功记录。
    older.created_at = now() - timedelta(days=1)
    if newest_status == "ready":
        newer.created_at = now() - timedelta(days=10)
    await db.flush()
    assert (
        await lesson_schedule.latest_unplayed_daily_lesson(db, SimpleNamespace(user_id=user.id, outline_id=uuid4()))
        is None
    )
    assert (
        await lesson_schedule.latest_unplayed_daily_lesson(db, SimpleNamespace(user_id=uuid4(), outline_id=outline.id))
        is None
    )
    rule.next_scheduled_at = now() + timedelta(minutes=5)
    await lesson_schedule.materialize(db, rule, outline)
    assert (rule.last_result is None) == skip


@pytest.mark.asyncio
@pytest.mark.parametrize("play_before_next_day", [False, True])
async def test_daily_skip_is_silent_durable_and_resumes_next_day_after_playback(
    data, monkeypatch, caplog, play_before_next_day
):
    from app.api.v1.lesson_schedules import today_lesson

    db, user, outline, kps = data
    current = now().replace(hour=12, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(lesson_schedule, "now", lambda: current)
    monkeypatch.setattr("app.core.clock.now", lambda: current)
    pick = AsyncMock(return_value=[kps[0].id])
    monkeypatch.setattr(lesson_schedule, "select_kps", pick)
    rule = await lesson_schedule.save(
        db, user, outline, LessonScheduleRequest(local_time="20:00", timezone="Asia/Shanghai")
    )
    previous = await _daily_history(db, user, outline, kps[0], rule, current - timedelta(days=8))
    # 兼容没有音频完成时间的历史成功课堂。
    previous.audio_completed_at = None
    rule.next_scheduled_at = current
    rule.last_result = "已安排"
    with caplog.at_level("INFO", logger=lesson_schedule.__name__):
        await lesson_schedule.materialize(db, rule, outline)
    assert rule.last_result is None
    for value in (user.id, outline.id, rule.id, previous.id):
        assert str(value) in caplog.text
    assert rule.last_result is None
    assert (await lesson_schedule.payload(db, rule))["last_result"] is None
    assert (await today_lesson(outline.id, db, user))["message"] is None
    first_next = rule.next_scheduled_at
    await db.refresh(previous)
    assert previous.playback_started_at is None and previous.listened_at is None
    # 重启/再次 tick 或当天开始播放，均不补生成当天已经跳过的课堂。
    previous.playback_started_at = current if play_before_next_day else None
    rule.next_scheduled_at = current
    await lesson_schedule.materialize(db, rule, outline)
    pick.assert_not_awaited()
    assert rule.next_scheduled_at == first_next
    current = first_next
    await lesson_schedule.materialize(db, rule, outline)
    if play_before_next_day:
        pick.assert_awaited_once()
        assert rule.last_result == "已安排"
    else:
        pick.assert_not_awaited()
        assert rule.last_result is None
