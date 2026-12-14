"""AI 引导式创建 — 文件素材 API 测试(上传/校验/通知/详情/备注/重试/删除/权限)。

AI 消化调用与 agent 回应轮全部 monkeypatch 成确定性桩(不触发真实 AI);
解析管线(提取/分节/状态机/恢复)走真实代码路径, 轮询 bundle 等待终态。
存储走本地后端(.env storage_type=local), 每个用例使用单独的测试账号。
"""

import asyncio
import hashlib
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from app.core.config import get_settings
from app.core.database import async_session_factory, engine
from app.core.security import create_access_token
from app.main import app
from app.models.file_security import FileSecurityEvent
from app.models.guided_outline import GuidedDraftFile
from app.models.user import User
from app.schemas.ai_response import FileChunkSummaryAIResponse, FileDigestAIResponse
from app.services import guided_files as gf
from app.services import guided_outline_generation as gen
from app.services.account_service import delete_account
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select


@pytest_asyncio.fixture(autouse=True)
async def _dispose_pool():
    yield
    await engine.dispose()


@pytest_asyncio.fixture
async def users():
    async with async_session_factory() as db:
        owner = User(
            password_hash="disabled-test-account", username=f"guided_file_{uuid4().hex[:12]}", nickname="文件测试"
        )
        other = User(
            password_hash="disabled-test-account", username=f"guided_file_{uuid4().hex[:12]}", nickname="其他用户"
        )
        db.add_all([owner, other])
        await db.flush()
        await db.commit()
        ids = (owner.id, other.id)
    yield ids
    tasks = [t for s in list(gen._guided_draft_tasks.values()) for t in s]
    tasks += [t for s in list(gf._file_tasks.values()) for t in s]
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    gen._guided_draft_tasks.clear()
    gf._file_tasks.clear()
    async with async_session_factory() as db:
        await db.execute(delete(FileSecurityEvent).where(FileSecurityEvent.user_id.in_(ids)))
        for user_id in ids:
            await delete_account(db, await db.get(User, user_id))
        await db.commit()


@pytest_asyncio.fixture
async def auth_client(users):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        client.headers["Authorization"] = f"Bearer {create_access_token({'sub': str(users[0])})}"
        yield client


@pytest_asyncio.fixture
async def bob_client(users):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        client.headers["Authorization"] = f"Bearer {create_access_token({'sub': str(users[1])})}"
        yield client


def _stub_agent_turn(monkeypatch) -> list[UUID]:
    calls: list[UUID] = []

    async def fake_turn(draft_id: UUID, user_id: UUID) -> None:
        calls.append(draft_id)

    async def fake_memo(draft_id: UUID, user_id: UUID) -> None:
        pass

    monkeypatch.setattr("app.api.v1.guided_outlines.run_agent_turn", fake_turn)
    monkeypatch.setattr("app.services.guided_outline_agent.run_memo_round", fake_memo)
    return calls


def _stub_digest(monkeypatch, response: FileDigestAIResponse | None = None, error: Exception | None = None):
    """把 guided_files 的 AI 调用换成确定性桩(分段摘要 + 最终消化)。"""
    calls: list[str] = []

    async def fake_call(*, schema, **kwargs):
        if error is not None:
            raise error
        if schema is FileChunkSummaryAIResponse:
            calls.append("chunk")
            return FileChunkSummaryAIResponse(summary="分段摘要。")
        calls.append("digest")
        return response or FileDigestAIResponse(
            digest="**文档定位**\n测试文档。\n**内容脉络**\n- 第一部分",
            summary_line="一份测试文档",
            doc_type="笔记",
            compliant=True,
        )

    monkeypatch.setattr(gf, "resolve_and_call_ai_json", fake_call)
    return calls


async def _start_draft(client: AsyncClient) -> UUID:
    resp = await client.post("/api/v1/outlines/guided/start")
    assert resp.status_code == 200
    return UUID(resp.json()["draft"]["id"])


async def _upload(client: AsyncClient, draft_id: UUID, name: str, content: bytes, mime: str = "text/plain"):
    return await client.post(
        f"/api/v1/outlines/guided/{draft_id}/files",
        files={"file": (name, content, mime)},
    )


async def _wait_file(client: AsyncClient, draft_id: UUID, file_id: str, statuses: set[str], timeout: float = 15.0):
    """轮询 bundle 直到文件到达目标状态, 返回文件 dict。"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        resp = await client.get(f"/api/v1/outlines/guided/{draft_id}")
        assert resp.status_code == 200
        for f in resp.json()["draft"]["files"]:
            if f["id"] == file_id and f["status"] in statuses:
                return f
        await asyncio.sleep(0.1)
    pytest.fail(f"文件 {file_id} 未在 {timeout}s 内到达状态 {statuses}")


pytestmark = pytest.mark.asyncio

TXT = "第一章 导论\n这是测试文件的正文内容, 用于验证提取与分节。\n第二章 方法\n方法论描述。"


async def test_upload_txt_reaches_ready_with_digest(auth_client, monkeypatch):
    _stub_agent_turn(monkeypatch)
    _stub_digest(monkeypatch)
    draft_id = await _start_draft(auth_client)

    resp = await _upload(auth_client, draft_id, "笔记.txt", TXT.encode())
    assert resp.status_code == 200
    files = resp.json()["draft"]["files"]
    assert len(files) == 1
    assert files[0]["filename"] == "笔记.txt"
    assert files[0]["file_type"] == "txt"
    assert files[0]["status"] in ("parsing", "digesting", "ready")
    file_id = files[0]["id"]

    done = await _wait_file(auth_client, draft_id, file_id, {"ready"})
    assert done["digest_summary"] == "一份测试文档"
    assert done["char_count"] > 0
    assert done["truncated"] is False

    detail = await auth_client.get(f"/api/v1/outlines/guided/{draft_id}/files/{file_id}")
    assert detail.status_code == 200
    data = detail.json()
    assert "文档定位" in data["digest"]
    assert len(data["sections"]) >= 1
    assert data["sections"][0]["index"] == 0


async def test_upload_rejects_unsupported_ext(auth_client, monkeypatch):
    _stub_agent_turn(monkeypatch)
    draft_id = await _start_draft(auth_client)
    resp = await _upload(auth_client, draft_id, "photo.png", b"\x89PNG...", "image/png")
    assert resp.status_code == 400
    assert "暂不支持" in resp.json()["detail"]


async def test_upload_rejects_oversize(auth_client, monkeypatch):
    _stub_agent_turn(monkeypatch)
    monkeypatch.setattr(get_settings(), "guided_file_max_bytes", 16)
    draft_id = await _start_draft(auth_client)
    resp = await _upload(auth_client, draft_id, "big.txt", b"x" * 100)
    assert resp.status_code == 400
    assert "上限" in resp.json()["detail"]


async def test_upload_count_cap(auth_client, monkeypatch):
    _stub_agent_turn(monkeypatch)
    _stub_digest(monkeypatch)
    monkeypatch.setattr(get_settings(), "guided_files_max_per_draft", 1)
    draft_id = await _start_draft(auth_client)
    first = await _upload(auth_client, draft_id, "a.txt", TXT.encode())
    assert first.status_code == 200
    second = await _upload(auth_client, draft_id, "b.txt", TXT.encode())
    assert second.status_code == 400
    assert "最多上传" in second.json()["detail"]


async def test_notify_appends_card_message_and_turn(auth_client, monkeypatch):
    calls = _stub_agent_turn(monkeypatch)
    _stub_digest(monkeypatch)
    draft_id = await _start_draft(auth_client)
    up = await _upload(auth_client, draft_id, "笔记.txt", TXT.encode())
    file_id = up.json()["draft"]["files"][0]["id"]

    resp = await auth_client.post(
        f"/api/v1/outlines/guided/{draft_id}/files-notify",
        json={"file_ids": [file_id]},
    )
    assert resp.status_code == 200
    body = resp.json()
    last = body["messages"][-1]
    assert last["role"] == "user"
    assert last["meta"] == {"card": "files", "attachment_ids": [file_id]}
    assert "上传了 1 个文件" in last["content"]
    assert "《笔记.txt》" in last["content"]
    assert calls == []


async def test_file_note_visible_message(auth_client, monkeypatch):
    calls = _stub_agent_turn(monkeypatch)
    _stub_digest(monkeypatch)
    draft_id = await _start_draft(auth_client)
    up = await _upload(auth_client, draft_id, "笔记.txt", TXT.encode())
    file_id = up.json()["draft"]["files"][0]["id"]
    await _wait_file(auth_client, draft_id, file_id, {"ready"})

    resp = await auth_client.post(
        f"/api/v1/outlines/guided/{draft_id}/files/{file_id}/note",
        json={"note": "重点看第二章"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["draft"]["files"][0]["user_note"] == "重点看第二章"
    last = body["messages"][-1]
    assert last["role"] == "user"
    assert "补充了说明" in last["content"]
    assert calls == []


async def test_delete_file_hides_content_and_keeps_history(auth_client, monkeypatch):
    _stub_agent_turn(monkeypatch)
    _stub_digest(monkeypatch)
    draft_id = await _start_draft(auth_client)
    up = await _upload(auth_client, draft_id, "笔记.txt", TXT.encode())
    file_id = up.json()["draft"]["files"][0]["id"]

    resp = await auth_client.delete(f"/api/v1/outlines/guided/{draft_id}/files/{file_id}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["draft"]["files"] == []
    assert "删除了素材《笔记.txt》" in body["messages"][-1]["content"]
    async with async_session_factory() as db:
        row = await db.get(GuidedDraftFile, UUID(file_id))
        assert row is not None and row.deleted_at is not None
        assert row.filename == "笔记.txt" and row.digest is None and row.extracted_text is None


async def test_retry_failed_file(auth_client, monkeypatch):
    _stub_agent_turn(monkeypatch)
    _stub_digest(monkeypatch, error=RuntimeError("AI 挂了"))
    draft_id = await _start_draft(auth_client)
    up = await _upload(auth_client, draft_id, "笔记.txt", TXT.encode())
    file_id = up.json()["draft"]["files"][0]["id"]

    failed = await _wait_file(auth_client, draft_id, file_id, {"failed"})
    assert failed["error_message"]

    _stub_digest(monkeypatch)  # 换成成功桩
    resp = await auth_client.post(f"/api/v1/outlines/guided/{draft_id}/files/{file_id}/retry")
    assert resp.status_code == 200
    done = await _wait_file(auth_client, draft_id, file_id, {"ready"})
    assert done["digest_summary"]


async def test_scanned_pdf_fails_with_readable_reason(auth_client, monkeypatch):
    import fitz

    _stub_agent_turn(monkeypatch)
    _stub_digest(monkeypatch)
    doc = fitz.open()
    doc.new_page()  # 无文字层
    raw = doc.tobytes()
    doc.close()

    draft_id = await _start_draft(auth_client)
    up = await _upload(auth_client, draft_id, "scan.pdf", raw, "application/pdf")
    assert up.status_code == 200
    file_id = up.json()["draft"]["files"][0]["id"]
    failed = await _wait_file(auth_client, draft_id, file_id, {"failed"})
    assert "扫描件" in failed["error_message"]


async def test_compliance_refusal_marks_failed(auth_client, monkeypatch):
    _stub_agent_turn(monkeypatch)
    _stub_digest(
        monkeypatch,
        response=FileDigestAIResponse(digest="", summary_line="", compliant=False, refusal_reason="内容不合规"),
    )
    draft_id = await _start_draft(auth_client)
    up = await _upload(auth_client, draft_id, "bad.txt", b"whatever")
    file_id = up.json()["draft"]["files"][0]["id"]
    failed = await _wait_file(auth_client, draft_id, file_id, {"failed"})
    assert failed["error_message"] == "内容不合规"


async def test_other_user_cannot_touch_files(auth_client, bob_client, monkeypatch):
    _stub_agent_turn(monkeypatch)
    _stub_digest(monkeypatch)
    draft_id = await _start_draft(auth_client)
    up = await _upload(auth_client, draft_id, "笔记.txt", TXT.encode())
    file_id = up.json()["draft"]["files"][0]["id"]

    resp = await bob_client.get(f"/api/v1/outlines/guided/{draft_id}/files/{file_id}")
    assert resp.status_code == 403
    resp = await bob_client.delete(f"/api/v1/outlines/guided/{draft_id}/files/{file_id}")
    assert resp.status_code == 403


async def test_long_text_uses_chunked_digest(auth_client, monkeypatch):
    """超过单段阈值时走 map-reduce: 分段摘要调用发生且最终 ready。"""
    _stub_agent_turn(monkeypatch)
    calls = _stub_digest(monkeypatch)
    monkeypatch.setattr(get_settings(), "guided_file_digest_chunk_chars", 200)
    long_text = ("段落内容。" * 40 + "\n") * 20
    draft_id = await _start_draft(auth_client)
    up = await _upload(auth_client, draft_id, "long.txt", long_text.encode())
    file_id = up.json()["draft"]["files"][0]["id"]
    done = await _wait_file(auth_client, draft_id, file_id, {"ready"})
    assert done["char_count"] > 200
    assert "chunk" in calls
    assert "digest" in calls


async def _security_events(user_id: UUID) -> list[FileSecurityEvent]:
    async with async_session_factory() as db:
        result = await db.execute(select(FileSecurityEvent).where(FileSecurityEvent.user_id == user_id))
        return list(result.scalars().all())


async def test_upload_rejects_disguised_exe_with_audit(auth_client, monkeypatch, users):
    _stub_agent_turn(monkeypatch)
    draft_id = await _start_draft(auth_client)
    payload = b"MZ\x90\x00" + b"\x00" * 500
    sha = hashlib.sha256(payload).hexdigest()

    resp = await _upload(auth_client, draft_id, "virus.pdf", payload, "application/pdf")
    assert resp.status_code == 400
    assert "扩展名不符" in resp.json()["detail"]

    # 审计留痕(独立会话, 主事务回滚后仍在)且不带文件行
    async with async_session_factory() as db:
        events = await _security_events(users[0])
        files = (await db.execute(select(GuidedDraftFile).where(GuidedDraftFile.draft_id == draft_id))).scalars().all()
    assert len(events) == 1
    assert events[0].kind == "upload_reject"
    assert events[0].sha256 == sha
    assert events[0].filename == "virus.pdf"
    assert files == []


async def test_upload_rejects_macro_docx_with_audit(auth_client, monkeypatch, users):
    import io
    import zipfile

    _stub_agent_turn(monkeypatch)
    draft_id = await _start_draft(auth_client)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", "<document/>")
        z.writestr("word/vbaProject.bin", b"\x01\x02macro")
    resp = await _upload(auth_client, draft_id, "macro.docx", buf.getvalue())
    assert resp.status_code == 400
    assert "宏" in resp.json()["detail"]
    events = await _security_events(users[0])
    assert [e.kind for e in events] == ["upload_reject"]


async def test_sha256_stored_on_success(auth_client, monkeypatch):
    _stub_agent_turn(monkeypatch)
    _stub_digest(monkeypatch)
    draft_id = await _start_draft(auth_client)
    content = TXT.encode()
    resp = await _upload(auth_client, draft_id, "笔记.txt", content)
    file_id = resp.json()["draft"]["files"][0]["id"]
    async with async_session_factory() as db:
        row = await db.get(GuidedDraftFile, UUID(file_id))
        assert row.sha256 == hashlib.sha256(content).hexdigest()


async def test_compliance_reject_audited(auth_client, monkeypatch, users):
    _stub_agent_turn(monkeypatch)
    _stub_digest(
        monkeypatch,
        response=FileDigestAIResponse(digest="", summary_line="", compliant=False, refusal_reason="内容不合规"),
    )
    draft_id = await _start_draft(auth_client)
    content = b"whatever"
    up = await _upload(auth_client, draft_id, "bad.txt", content)
    file_id = up.json()["draft"]["files"][0]["id"]
    await _wait_file(auth_client, draft_id, file_id, {"failed"})
    events = await _security_events(users[0])
    assert [e.kind for e in events] == ["compliance_reject"]
    assert events[0].sha256 == hashlib.sha256(content).hexdigest()
