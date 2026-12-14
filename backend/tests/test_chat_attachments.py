"""Real shared APIs/pipeline/ownership with deterministic model responses."""

import asyncio
from typing import ClassVar
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from app.core.clock import now, today
from app.core.database import async_session_factory, engine
from app.core.security import create_access_token
from app.main import app
from app.models.chat_attachment import ChatAttachment
from app.models.dispute import Dispute
from app.models.easy_lesson import EasyLesson
from app.models.guided_outline import GuidedOutlineDraft
from app.models.knowledge_card import KpKnowledgeCard
from app.models.knowledge_point import KnowledgePoint
from app.models.lesson_chat import LessonChatConversation
from app.models.outline import Outline
from app.models.question import Question
from app.models.response import Response
from app.models.session import Session
from app.models.user import User
from app.schemas.ai_response import FileDigestAIResponse
from app.services import attachment_processing as processing
from app.services import card_chat, dispute, guided_outline_agent, lesson_chat, outline_edit
from app.services.agent_runner import AgentResult
from app.services.chat_attachments import FileDigestParams, FileSectionParams, register_attachment_tools
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

pytestmark = pytest.mark.asyncio


class Runner:
    instances: ClassVar[list["Runner"]] = []

    def __init__(self, **kwargs):
        self.tools = {}
        self.messages = []
        self.instances.append(self)

    def register_tool(self, name, description, schema, handler):
        self.tools[name] = handler

    async def run(self, messages, **kwargs):
        self.messages = messages
        final_format = kwargs.get("final_response_format")
        if final_format and final_format["json_schema"]["name"] == "FollowUpResponse":
            text = '{"response":"已收到资料。","off_topic":false}'
        else:
            text = '{"response":"已收到资料。","kp_ids":[]}'
        return AgentResult(final_text=text, iterations=1, total_tokens=1, completion_rounds=0)


@pytest_asyncio.fixture
async def setup(monkeypatch):
    for module in (card_chat, dispute, guided_outline_agent, lesson_chat, outline_edit):
        monkeypatch.setattr(module, "AgentRunner", Runner)

    async def digest(**kwargs):
        return FileDigestAIResponse(
            digest="附件摘要：测试材料中的公式为 a²+b²=c²。", summary_line="测试材料摘要", compliant=True
        )

    monkeypatch.setattr(processing, "resolve_and_call_ai_json", digest)
    async with async_session_factory() as db:
        user = User(username=f"attachment_{uuid4().hex[:12]}", nickname="附件测试", password_hash="unused")
        db.add(user)
        await db.flush()
        outline = Outline(user_id=user.id, domain="附件测试", depth_type="basic", status="active", chapters_json=[])
        db.add(outline)
        await db.flush()
        kp = KnowledgePoint(outline_id=outline.id, title="测试原理", chapter_index=0, order_index=0)
        db.add(kp)
        await db.flush()
        question = Question(outline_id=outline.id, kp_id=kp.id, content_json={"stem": "测试题目"}, standard_answer="A")
        session = Session(user_id=user.id, kp_queue=[])
        db.add_all([question, session])
        await db.flush()
        response = Response(question_id=question.id, session_id=session.id, user_answer="A", final_verdict="ai_correct")
        db.add(response)
        await db.flush()
        followup = Dispute(response_id=response.id, dialogue_json=[])
        draft = GuidedOutlineDraft(user_id=user.id)
        lesson = EasyLesson(
            user_id=user.id,
            outline_id=outline.id,
            kp_id=kp.id,
            lesson_date=today(),
            status="ready",
            script_text="课程讨论直角三角形的性质。",
        )
        db.add_all(
            [
                followup,
                draft,
                lesson,
                KpKnowledgeCard(
                    kp_id=kp.id,
                    user_id=user.id,
                    status="ready",
                    card_json={"version": 1, "one_liner": "测试", "key_terms": [], "sections": []},
                ),
            ]
        )
        await db.commit()
        ids = {
            "user": user.id,
            "guided": draft.id,
            "edit": outline.id,
            "card": kp.id,
            "dispute": followup.id,
            "response": response.id,
            "lesson": lesson.id,
        }
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {create_access_token({'sub': str(ids['user'])})}"},
    ) as client:
        yield client, ids
    for owner_tasks in list(processing._file_tasks.values()):
        for task in list(owner_tasks):
            task.cancel()
    await asyncio.gather(*(task for tasks in processing._file_tasks.values() for task in tasks), return_exceptions=True)
    from app.services.account_service import delete_account

    async with async_session_factory() as db:
        await delete_account(db, await db.get(User, ids["user"]))
        await db.commit()
    await engine.dispose()


async def upload_and_wait(client, path, name="材料.txt"):
    response = await client.post(
        f"{path}/files", files={"file": (name, "测试原文：直角三角形满足 a²+b²=c²。".encode(), "text/plain")}
    )
    assert response.status_code == 201, response.text
    file_id = response.json()["id"]
    for _ in range(100):
        detail = await client.get(f"{path}/files/{file_id}")
        if detail.json()["status"] == "ready":
            return detail.json()
        await asyncio.sleep(0.03)
    pytest.fail(detail.text)


@pytest.mark.parametrize("scope", ["guided", "edit", "card", "dispute", "lesson"])
async def test_shared_pipeline_batch_tools_and_history(setup, scope):
    client, ids = setup
    path = f"/api/v1/chat-attachments/{scope}/{ids[scope]}"
    detail = await upload_and_wait(client, path)
    file_id = detail["id"]
    assert "a²+b²=c²" in detail["digest"]
    assert detail["sections"]
    body = {"batch_id": str(uuid4()), "file_ids": [file_id]}
    reply = await client.post(f"{path}/notify", json=body)
    assert reply.status_code == 200, reply.text
    if scope in {"guided", "edit"}:
        goal = reply.json()["conversation"]
        if scope == "edit":
            goal = goal["conversation"]
        assert any("资料已收到。处理进度和摘要可在资料卡中查看" in message["content"] for message in goal["messages"])
    run_count = len(Runner.instances)
    duplicate = await client.post(f"{path}/notify", json=body)
    assert duplicate.status_code == 200, duplicate.text
    assert len(Runner.instances) == run_count
    runner = Runner.instances[-1]
    assert {"get_file_digest", "read_file_section"} <= runner.tools.keys()
    assert "摘要" in await runner.tools["get_file_digest"](FileDigestParams(file_id=file_id))
    assert "测试原文" in await runner.tools["read_file_section"](FileSectionParams(file_id=file_id, section=0))
    noted = await client.patch(f"{path}/files/{file_id}/note", json={"note": "重点关注公式"})
    assert noted.status_code == 200
    assert "重点关注公式" in await runner.tools["get_file_digest"](FileDigestParams(file_id=file_id))
    assert file_id in reply.text
    deleted = await client.delete(f"{path}/files/{file_id}")
    assert deleted.status_code == 200 and deleted.json()["status"] == "deleted"
    assert "FILE_DELETED" in await runner.tools["get_file_digest"](FileDigestParams(file_id=file_id))
    assert (await client.get(f"{path}/files")).json()[0]["status"] == "deleted"


async def test_cross_conversation_and_clear_isolation(setup):
    client, ids = setup
    path = f"/api/v1/chat-attachments/card/{ids['card']}"
    detail = await upload_and_wait(client, path)
    runner = Runner()
    register_attachment_tools(runner, "dispute", ids["dispute"], ids["user"])
    assert "FILE_NOT_FOUND" in await runner.tools["get_file_digest"](FileDigestParams(file_id=detail["id"]))
    await client.post(f"{path}/notify", json={"batch_id": str(uuid4()), "file_ids": [detail["id"]]})
    result = await client.post(f"/api/v1/knowledge-cards/{ids['card']}/chat/clear")
    assert result.status_code == 200, result.text
    register_attachment_tools(runner, "card", ids["card"], ids["user"])
    assert "FILE_NOT_FOUND" in await runner.tools["get_file_digest"](FileDigestParams(file_id=detail["id"]))
    assert (await client.get(f"{path}/files")).json() == []
    assert (await client.get(f"{path}/files/{detail['id']}")).status_code == 404
    assert not await processing._update_file(UUID(detail["id"]), lambda row: setattr(row, "digest", "陈旧写入"))


async def test_old_task_cannot_restore_deleted_or_retried_file(setup):
    client, ids = setup
    path = f"/api/v1/chat-attachments/guided/{ids['guided']}"
    detail = await upload_and_wait(client, path)
    file_id = UUID(detail["id"])
    async with async_session_factory() as db:
        row = await db.get(ChatAttachment, file_id)
        old_attempt = row.attempts
        row.attempts += 1
        await db.commit()
    assert not await processing._update_file(file_id, lambda row: setattr(row, "digest", "陈旧写入"), old_attempt)
    await client.delete(f"{path}/files/{file_id}")
    assert not await processing._update_file(file_id, lambda row: setattr(row, "digest", "陈旧写入"))


async def test_edit_reads_original_materials_without_mutating_them(setup):
    client, ids = setup
    original = await upload_and_wait(client, f"/api/v1/chat-attachments/guided/{ids['guided']}")
    async with async_session_factory() as db:
        row = await db.get(ChatAttachment, UUID(original["id"]))
        row.draft_id, row.outline_id = None, ids["edit"]
        await db.commit()
    path = f"/api/v1/chat-attachments/edit/{ids['edit']}"
    listed = (await client.get(f"{path}/files")).json()
    assert listed[0]["id"] == original["id"] and listed[0]["read_only"]
    target = f"{path}/files/{original['id']}"
    assert (await client.patch(f"{target}/note", json={"note": "不应修改"})).status_code == 409
    assert (await client.post(f"{target}/retry")).status_code == 409
    assert (await client.delete(target)).status_code == 409
    runner = Runner()
    register_attachment_tools(runner, "edit", ids["edit"], ids["user"])
    assert "a²+b²=c²" in await runner.tools["get_file_digest"](FileDigestParams(file_id=original["id"]))
    added = await upload_and_wait(client, path, "新增资料.txt")
    assert not added["read_only"]
    async with async_session_factory() as db:
        row = await db.get(ChatAttachment, UUID(added["id"]))
        assert row.edit_id is not None and row.outline_id is None and row.draft_id is None


async def test_clear_during_digest_cannot_restore_attachment(setup, monkeypatch):
    client, ids = setup
    path = f"/api/v1/chat-attachments/card/{ids['card']}"
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed_digest(**kwargs):
        started.set()
        await release.wait()
        return FileDigestAIResponse(digest="清空前的摘要", summary_line="陈旧结果", compliant=True)

    monkeypatch.setattr(processing, "resolve_and_call_ai_json", delayed_digest)
    uploaded = await client.post(f"{path}/files", files={"file": ("资料.txt", b"content", "text/plain")})
    assert uploaded.status_code == 201
    await asyncio.wait_for(started.wait(), timeout=5)
    tasks = [task for group in processing._file_tasks.values() for task in group]
    assert (await client.post(f"/api/v1/knowledge-cards/{ids['card']}/chat/clear")).status_code == 200
    release.set()
    await asyncio.wait_for(asyncio.gather(*tasks), timeout=5)
    assert (await client.get(f"{path}/files")).json() == []
    assert (await client.get(f"{path}/files/{uploaded.json()['id']}")).status_code == 404


async def test_archive_followup_retains_attachment_tools(setup):
    client, ids = setup
    path = f"/api/v1/chat-attachments/dispute/{ids['dispute']}"
    detail = await upload_and_wait(client, path)
    async with async_session_factory() as db:
        question = await db.scalar(select(Question).where(Question.kp_id == ids["card"]))
        question.kp_id = None
        await db.commit()
    response = await client.post(
        f"/api/v1/disputes/{ids['dispute']}/chat", json={"message": "请根据附件解释公式", "request_id": str(uuid4())}
    )
    assert response.status_code == 200, response.text
    assert "get_file_digest" in Runner.instances[-1].tools
    assert detail["id"] in Runner.instances[-1].messages[0]["content"]


async def test_reject_bad_format_and_accept_supported_attachment(setup, monkeypatch):
    client, ids = setup
    path = f"/api/v1/chat-attachments/card/{ids['card']}"
    bad = await client.post(f"{path}/files", files={"file": ("图片.png", b"image", "image/png")})
    assert bad.status_code == 400
    detail = await upload_and_wait(client, path)
    assert (await client.get(f"{path}/files/{detail['id']}")).status_code == 200


async def test_cross_user_permission_and_pending_tools(setup):
    client, ids = setup
    path = f"/api/v1/chat-attachments/guided/{ids['guided']}"
    detail = await upload_and_wait(client, path)
    async with async_session_factory() as db:
        other = User(username=f"attachment_other_{uuid4().hex[:8]}", nickname="其他用户", password_hash="unused")
        db.add(other)
        await db.flush()
        other_id = other.id
        row = await db.get(ChatAttachment, UUID(detail["id"]))
        row.status = "digesting"
        await db.commit()
    try:
        token = create_access_token({"sub": str(other_id)})
        rejected = await client.get(f"{path}/files/{detail['id']}", headers={"Authorization": f"Bearer {token}"})
        assert rejected.status_code in (403, 404)
        runner = Runner()
        register_attachment_tools(runner, "guided", ids["guided"], other_id)
        assert "FILE_NOT_FOUND" in await runner.tools["get_file_digest"](FileDigestParams(file_id=detail["id"]))
        register_attachment_tools(runner, "guided", ids["guided"], ids["user"])
        assert "STILL_PROCESSING" in await runner.tools["get_file_digest"](FileDigestParams(file_id=detail["id"]))
    finally:
        async with async_session_factory() as db:
            await db.delete(await db.get(User, other_id))
            await db.commit()


async def test_count_limit_excludes_deleted_files(setup):
    client, ids = setup
    path = f"/api/v1/chat-attachments/guided/{ids['guided']}"
    async with async_session_factory() as db:
        records = [
            ChatAttachment(
                user_id=ids["user"],
                draft_id=ids["guided"],
                filename=f"资料{i}.txt",
                file_type="txt",
                status="ready",
                digest="摘要",
                size_bytes=20,
            )
            for i in range(10)
        ]
        db.add_all(records)
        await db.commit()
        removable_id = records[0].id
    denied = await client.post(f"{path}/files", files={"file": ("超限.txt", b"text", "text/plain")})
    assert denied.status_code == 400
    assert "10" in denied.text
    await client.delete(f"{path}/files/{removable_id}")
    allowed = await upload_and_wait(client, path, "替代资料.txt")
    assert allowed["status"] == "ready"


async def test_notify_does_not_wait_for_understanding(setup, monkeypatch):
    client, ids = setup
    path = f"/api/v1/chat-attachments/dispute/{ids['dispute']}"
    release = asyncio.Event()

    async def slow_digest(**kwargs):
        await release.wait()
        return FileDigestAIResponse(digest="延迟摘要", summary_line="完成", compliant=True)

    monkeypatch.setattr(processing, "resolve_and_call_ai_json", slow_digest)
    result = await client.post(f"{path}/files", files={"file": ("资料.txt", b"content", "text/plain")})
    file_id = result.json()["id"]
    response = await client.post(f"{path}/notify", json={"batch_id": str(uuid4()), "file_ids": [file_id]})
    assert response.status_code == 200, response.text
    assert response.json()["files"][0]["status"] in ("parsing", "digesting")
    assert "STILL_PROCESSING" in await Runner.instances[-1].tools["get_file_digest"](FileDigestParams(file_id=file_id))
    release.set()


async def test_target_deletion_preserves_followup_files_but_cleans_card_and_edit(setup):
    from app.services.outline_service import delete_outline

    client, ids = setup
    documents = {}
    for scope in ("card", "edit", "dispute", "lesson"):
        documents[scope] = await upload_and_wait(client, f"/api/v1/chat-attachments/{scope}/{ids[scope]}")
    async with async_session_factory() as db:
        await delete_outline(db, ids["edit"], ids["user"])
        await db.commit()
        assert await db.get(ChatAttachment, UUID(documents["card"]["id"])) is None
        assert await db.get(ChatAttachment, UUID(documents["edit"]["id"])) is None
        assert await db.get(ChatAttachment, UUID(documents["lesson"]["id"])) is None
        kept = await db.get(ChatAttachment, UUID(documents["dispute"]["id"]))
        assert kept.digest and kept.extracted_text
    response = await client.get(f"/api/v1/disputes/by-response/{ids['response']}")
    assert response.status_code == 200
    runner = Runner()
    register_attachment_tools(runner, "dispute", ids["dispute"], ids["user"])
    assert "摘要" in await runner.tools["get_file_digest"](FileDigestParams(file_id=documents["dispute"]["id"]))


@pytest.mark.parametrize("scope", ["card", "edit"])
async def test_concurrent_first_load_creates_only_one_owner(setup, scope):
    client, ids = setup
    path = f"/api/v1/chat-attachments/{scope}/{ids[scope]}/files"
    responses = await asyncio.gather(client.get(path), client.get(path))
    assert [response.status_code for response in responses] == [200, 200]
    assert all(response.json() == [] for response in responses)


async def test_lesson_upload_position_history_and_scope_isolation(setup):
    client, ids = setup
    path = f"/api/v1/chat-attachments/lesson/{ids['lesson']}"
    detail = await upload_and_wait(client, path, "课程资料.txt")
    body = {"batch_id": str(uuid4()), "file_ids": [detail["id"]], "position_seconds": 75.5}
    response = await client.post(f"{path}/notify", json=body)
    assert response.status_code == 200, response.text
    messages = response.json()["conversation"]["messages"]
    assert messages[0]["attachment_ids"] == [detail["id"]]
    assert messages[0]["position_seconds"] == 75.5
    history = await client.get(f"/api/v1/easy-lessons/{ids['lesson']}/chat")
    assert history.json()["messages"] == messages
    assert detail["id"] in Runner.instances[-1].messages[0]["content"]
    # Attachments persist and remain accessible in ordinary text turns, beyond upload acknowledgments.
    text = await client.post(
        f"/api/v1/easy-lessons/{ids['lesson']}/chat",
        json={"message": "请结合附件解释", "request_id": str(uuid4()), "position_seconds": 80},
    )
    assert text.status_code == 200, text.text
    assert detail["id"] in Runner.instances[-1].messages[0]["content"]
    isolated = Runner()
    register_attachment_tools(isolated, "card", ids["card"], ids["user"])
    assert "FILE_NOT_FOUND" in await isolated.tools["get_file_digest"](FileDigestParams(file_id=detail["id"]))
    mismatch = await client.post(f"/api/v1/chat-attachments/card/{ids['card']}/notify", json=body)
    assert mismatch.status_code == 404
    # Replay a completed upload batch: no new turn.
    before = len(Runner.instances)
    assert (await client.post(f"{path}/notify", json=body)).status_code == 200
    assert len(Runner.instances) == before


async def test_concurrent_lesson_attachment_initialization_is_idempotent(setup):
    client, ids = setup
    path = f"/api/v1/chat-attachments/lesson/{ids['lesson']}/files"
    responses = await asyncio.gather(client.get(path), client.get(path))
    assert [response.status_code for response in responses] == [200, 200]
    async with async_session_factory() as db:
        convs = list(
            (
                await db.scalars(
                    select(LessonChatConversation).where(LessonChatConversation.lesson_id == ids["lesson"])
                )
            ).all()
        )
        assert len(convs) == 1


async def test_foreign_user_cannot_read_lesson_attachments(setup):
    client, ids = setup
    path = f"/api/v1/chat-attachments/lesson/{ids['lesson']}"
    file = await upload_and_wait(client, path)
    async with async_session_factory() as db:
        other = User(username=f"other_attach_{uuid4().hex[:10]}", nickname="隔离测试", password_hash="unused")
        db.add(other)
        await db.commit()
        other_id = other.id
    try:
        headers = {"Authorization": f"Bearer {create_access_token({'sub': str(other_id)})}"}
        assert (await client.get(f"{path}/files", headers=headers)).status_code == 404
        assert (await client.get(f"{path}/files/{file['id']}", headers=headers)).status_code == 404
    finally:
        async with async_session_factory() as db:
            await db.delete(await db.get(User, other_id))
            await db.commit()


async def test_lesson_upload_fails_without_charging_or_losing_file(setup, monkeypatch):
    client, ids = setup
    path = f"/api/v1/chat-attachments/lesson/{ids['lesson']}"
    detail = await upload_and_wait(client, path)

    async def fail(*args, **kwargs):
        from app.services.ai_call import AIResponseError

        raise AIResponseError("模型故障")

    monkeypatch.setattr(lesson_chat.AgentRunner, "run", fail)
    response = await client.post(f"{path}/notify", json={"batch_id": str(uuid4()), "file_ids": [detail["id"]]})
    assert response.status_code == 502
    data = (await client.get(f"/api/v1/easy-lessons/{ids['lesson']}/chat")).json()
    assert data["messages"] == []
    assert (await client.get(f"{path}/files/{detail['id']}")).json()["status"] == "ready"


async def test_lesson_deletion_cleans_files_and_keeps_archived_course_files(setup):
    from app.services.outline_service import delete_outline

    client, ids = setup
    path = f"/api/v1/chat-attachments/lesson/{ids['lesson']}"
    detail = await upload_and_wait(client, path)
    async with async_session_factory() as db:
        lesson = await db.get(EasyLesson, ids["lesson"])
        lesson.listened_at = now()
        await db.commit()
        await delete_outline(db, ids["edit"], ids["user"])
        await db.commit()
        assert await db.get(ChatAttachment, UUID(detail["id"])) is not None
    assert (await client.get(f"{path}/files/{detail['id']}")).status_code == 200


async def test_stale_identity_map_cannot_downgrade_completed_attachment(setup):
    from app.services.chat_attachments import context, files

    client, ids = setup
    detail = await upload_and_wait(client, f"/api/v1/chat-attachments/guided/{ids['guided']}")
    file_id = UUID(detail["id"])
    async with async_session_factory() as stale_db:
        row = await stale_db.get(ChatAttachment, file_id)
        row.status = "digesting"
        # Simulate an older request's cached row, without writing it back.
        from sqlalchemy.orm.attributes import set_committed_value

        set_committed_value(row, "status", "digesting")
        user = await stale_db.get(User, ids["user"])
        ctx = await context(stale_db, "guided", ids["guided"], user)
        result = await files(stale_db, ctx)
        assert result[0].status == "ready"
    await processing._fail_file(file_id, "服务重启，文件理解已中断")
    async with async_session_factory() as db:
        assert (await db.get(ChatAttachment, file_id)).status == "ready"
