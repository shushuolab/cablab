"""目标知识点管理，所有操作经过归属及版本校验。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.user import User
from app.schemas.outline_edit import (
    EditChatRequest,
    EditCommitRequest,
    EditRetryRequest,
    EditSettingsRequest,
    RestoreKpRequest,
)
from app.services import outline_edit as service
from app.services.task_guard import serialized_action

router = APIRouter(prefix="/outlines/{outline_id}/knowledge-points/edit", tags=["outline-edits"])
Db = Annotated[AsyncSession, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]


async def context(db: AsyncSession, outline_id: UUID, user: User):
    outline = await service.owned_outline(db, outline_id, user.id, lock=True)
    return outline, await service.get_edit(db, outline)


@router.get("")
async def get_edit(outline_id: UUID, db: Db, user: CurrentUser):
    outline, edit = await context(db, outline_id, user)
    return await service.bundle(db, outline, edit)


@router.post("/chat")
@serialized_action("outline-edit-turn", "outline_id")
async def chat(outline_id: UUID, body: EditChatRequest, db: Db, user: CurrentUser):
    outline, edit = await context(db, outline_id, user)
    previous = next((m for m in [*edit.history, *edit.messages] if m.get("request_id") == str(body.request_id)), None)
    if previous is not None:
        if previous.get("content") != body.message:
            raise HTTPException(409, "请求内容已变化，请重新提交")
        return await service.bundle(db, outline, edit)
    if edit.revision != body.revision:
        raise HTTPException(409, "方案已更新，请重新加载")
    try:
        await service.chat(db, outline, edit, body.message, request_id=body.request_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return await service.bundle(db, outline, edit)


@router.post("/retry-chat")
@serialized_action("outline-edit-turn", "outline_id")
async def retry_chat(outline_id: UUID, body: EditRetryRequest, db: Db, user: CurrentUser):
    outline, edit = await context(db, outline_id, user)
    await service.chat(db, outline, edit, "", retry_message_id=body.message_id)
    return await service.bundle(db, outline, edit)


@router.patch("/settings")
async def settings(outline_id: UUID, body: EditSettingsRequest, db: Db, user: CurrentUser):
    outline, edit = await context(db, outline_id, user)
    await service.save_settings(db, outline, edit, body)
    return await service.bundle(db, outline, edit)


@router.post("/restore")
async def restore(outline_id: UUID, body: RestoreKpRequest, db: Db, user: CurrentUser):
    import copy
    from uuid import uuid4

    outline, edit = await context(db, outline_id, user)
    service.ensure_chat_idle(edit)
    if edit.revision != body.revision:
        raise HTTPException(409, "方案已更新，请重新加载")
    kp = next((k for k in await service.all_kps(db, outline.id) if k.id == body.kp_id and k.removed_at), None)
    if kp is None:
        raise HTTPException(404, "没有可恢复的知识点")
    chapters = copy.deepcopy(edit.chapters)
    if any(k["id"] == str(kp.id) for ch in chapters for k in ch["knowledge_points"]):
        return await service.bundle(db, outline, edit)
    if not chapters:
        chapters = [{"title": "知识点", "description": "", "knowledge_points": []}]
    chapters[min(kp.chapter_index, len(chapters) - 1)]["knowledge_points"].append(service.kp_data(kp))
    edit.chapters = chapters
    edit.messages = [
        *edit.messages,
        {"id": str(uuid4()), "role": "user", "content": f"恢复「{kp.title}」"},
        {"id": str(uuid4()), "role": "ai", "content": "已加入调整方案，保存后恢复学习。", "chapters": chapters},
    ]
    edit.revision += 1
    return await service.bundle(db, outline, edit)


@router.post("/commit")
async def commit(outline_id: UUID, body: EditCommitRequest, db: Db, user: CurrentUser):
    outline, edit = await context(db, outline_id, user)
    await service.commit(db, outline, edit, body.revision, body.base_revision)
    return await service.bundle(db, outline, edit)


@router.post("/discard")
async def discard(outline_id: UUID, body: EditCommitRequest, db: Db, user: CurrentUser):
    outline, edit = await context(db, outline_id, user)
    service.ensure_chat_idle(edit)
    if edit.revision != body.revision:
        raise HTTPException(409, "方案已更新，请重新加载")
    edit.chapters = service.current_chapters(outline, await service.all_kps(db, outline.id))
    edit.history = [*edit.history, *edit.messages]
    edit.messages = []
    edit.base_revision = outline.revision
    edit.revision += 1
    return await service.bundle(db, outline, edit)


@router.get("/agent-activity")
async def agent_activity(outline_id: UUID, db: Db, user: CurrentUser):
    from sqlalchemy import select

    from app.models.outline_edit import OutlineEdit
    from app.services.agent_activity import get_activity, make_activity_key

    await service.owned_outline(db, outline_id, user.id)
    edit = (await db.execute(select(OutlineEdit).where(OutlineEdit.outline_id == outline_id))).scalar_one_or_none()
    return {"activity": get_activity(make_activity_key("outline_edit", edit.id)) if edit else None}


@router.get("/materials/{file_id}")
async def material_detail(outline_id: UUID, file_id: UUID, db: Db, user: CurrentUser):
    from sqlalchemy import select

    from app.models.guided_outline import GuidedDraftFile
    from app.schemas.guided_outline import GuidedFileDetailResponse

    await service.owned_outline(db, outline_id, user.id)
    row = (
        await db.execute(
            select(GuidedDraftFile).where(GuidedDraftFile.id == file_id, GuidedDraftFile.outline_id == outline_id)
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(404, "素材不存在")
    return GuidedFileDetailResponse(
        id=row.id,
        filename=row.filename,
        file_type=row.file_type,
        size_bytes=row.size_bytes,
        status=row.status,
        digest=row.digest,
        digest_summary=row.digest_summary,
        user_note=row.user_note,
        char_count=row.char_count,
        truncated=row.truncated,
        sections=[{"index": s["index"], "label": s["label"]} for s in row.sections_json or []],
        created_at=row.created_at,
    )
