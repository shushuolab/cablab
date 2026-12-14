"""Shared file APIs for all text AI conversations."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.user import User
from app.schemas.chat_attachment import (
    AttachmentDetailResponse,
    AttachmentNoteRequest,
    AttachmentNotifyRequest,
    AttachmentNotifyResponse,
    AttachmentResponse,
)
from app.schemas.learning_material import MaterialLinkRequest
from app.services import attachment_processing as processing
from app.services import chat_attachments as service

router = APIRouter(prefix="/chat-attachments/{scope}/{owner_id}", tags=["chat-attachments"])
Db = Annotated[AsyncSession, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]
Scope = service.AttachmentScope


@router.post("/links", status_code=201, response_model=AttachmentResponse)
async def add_link(scope: Scope, owner_id: UUID, body: MaterialLinkRequest, db: Db, user: CurrentUser):
    from app.services.material_web import import_link

    ctx = await service.context(db, scope, owner_id, user)
    await service.require_writable(db, ctx)
    row = await import_link(db, ctx, body.url)
    await db.commit()
    return service.payload(row, ctx)


@router.get("/files", response_model=list[AttachmentResponse])
async def list_files(scope: Scope, owner_id: UUID, db: Db, user: CurrentUser):
    ctx = await service.context(db, scope, owner_id, user)
    result = await service.file_list(db, ctx)
    await db.commit()
    return result


@router.post("/files", status_code=201, response_model=AttachmentResponse)
async def upload(scope: Scope, owner_id: UUID, db: Db, user: CurrentUser, file: Annotated[UploadFile, File()]):
    ctx = await service.context(db, scope, owner_id, user)
    await service.require_writable(db, ctx)
    try:
        row = await processing.save_uploaded_file(
            db, ctx.parent, user.id, file, owner_fields={ctx.field: ctx.parent_id}
        )
        await db.commit()
    except processing.GuidedFileError as exc:
        await db.rollback()
        raise HTTPException(400, str(exc)) from exc
    processing.dispatch_file_processing(row.id, ctx.parent_id, user.id)
    return service.payload(row, ctx)


@router.post("/notify", response_model=AttachmentNotifyResponse)
async def notify(scope: Scope, owner_id: UUID, body: AttachmentNotifyRequest, db: Db, user: CurrentUser):
    ctx = await service.context(db, scope, owner_id, user)
    return await service.notify_batch(db, ctx, user, body)


@router.get("/files/{file_id}", response_model=AttachmentDetailResponse)
async def detail(scope: Scope, owner_id: UUID, file_id: UUID, db: Db, user: CurrentUser):
    ctx = await service.context(db, scope, owner_id, user)
    await service.files(db, ctx)
    row = await service.get_file(db, ctx, file_id)
    result = service.payload(row, ctx, detail=True)
    await db.commit()
    return result


@router.get("/files/{file_id}/sections/{index}")
async def section(scope: Scope, owner_id: UUID, file_id: UUID, index: int, db: Db, user: CurrentUser):
    ctx = await service.context(db, scope, owner_id, user)
    row = await service.get_file(db, ctx, file_id)
    if row.deleted_at is not None or row.status != "ready":
        raise HTTPException(409, "资料尚不可读取，请等待完成或重试")
    try:
        text, segment = processing.read_section(row, index)
    except processing.GuidedFileError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"index": index, "title": segment["label"], "text": text}


async def mutable_file(db, ctx, file_id):
    row = await service.get_file(db, ctx, file_id, lock=True)
    if service.payload(row, ctx)["read_only"] or (ctx.scope == "guided" and ctx.parent.status != "active"):
        raise HTTPException(409, "该资料仅可查看")
    return row


@router.patch("/files/{file_id}/note", response_model=AttachmentDetailResponse)
async def note(scope: Scope, owner_id: UUID, file_id: UUID, body: AttachmentNoteRequest, db: Db, user: CurrentUser):
    ctx = await service.context(db, scope, owner_id, user)
    row = await mutable_file(db, ctx, file_id)
    if row.deleted_at is not None:
        raise HTTPException(409, "附件已删除")
    row.user_note = body.note.strip() or None
    return service.payload(row, ctx, detail=True)


@router.post("/files/{file_id}/retry", response_model=AttachmentResponse)
async def retry(scope: Scope, owner_id: UUID, file_id: UUID, db: Db, user: CurrentUser):
    from app.services.generation_jobs import generation_jobs

    await generation_jobs.lock(db, user.id)
    ctx = await service.context(db, scope, owner_id, user)
    row = await mutable_file(db, ctx, file_id)
    if row.status != "failed" or row.deleted_at is not None or not row.storage_key or row.original_purged:
        raise HTTPException(409, "该附件无法重试，请重新上传")
    await generation_jobs.reserve_attempt(
        db, user.id, "attachment", f"attachment:{row.id}", context={"file_id": str(row.id)}
    )
    row.status, row.error_message = "parsing", None
    row.attempts += 1
    await db.commit()
    processing.dispatch_file_processing(row.id, ctx.parent_id, user.id)
    return service.payload(row, ctx)


@router.delete("/files/{file_id}", response_model=AttachmentResponse)
async def delete(scope: Scope, owner_id: UUID, file_id: UUID, db: Db, user: CurrentUser):
    ctx = await service.context(db, scope, owner_id, user)
    row = await mutable_file(db, ctx, file_id)
    await service.delete_file(db, ctx, row)
    return service.payload(row, ctx)
