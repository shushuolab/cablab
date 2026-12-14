"""Thin authenticated material-workspace endpoints for every conversation entry."""

from uuid import UUID

from fastapi import APIRouter, HTTPException
from sqlalchemy import select

from app.api.v1.chat_attachments import CurrentUser, Db, Scope
from app.models.learning_material import MaterialEditTurn, MaterialVersion
from app.schemas.learning_material import (
    AcceptMaterialProposals,
    MaterialAdoptRequest,
    MaterialChatRequest,
    MaterialEditRequest,
    MaterialModeRequest,
    MaterialRevisionRequest,
)
from app.services import background_jobs, chat_attachments, material_edit
from app.services import learning_materials as service
from app.services.generation_jobs import generation_jobs

router = APIRouter(prefix="/chat-attachments/{scope}/{owner_id}/materials", tags=["learning-materials"])


async def context(db, scope, owner_id, user):
    ctx = await chat_attachments.context(db, scope, owner_id, user)
    ws = await service.workspace(db, ctx)
    return ctx, ws


@router.get("")
async def get_workspace(scope: Scope, owner_id: UUID, db: Db, user: CurrentUser):
    _, ws = await context(db, scope, owner_id, user)
    payload = await service.bundle(db, ws)
    await db.commit()
    return payload


@router.post("/adopt", status_code=202)
async def adopt(scope: Scope, owner_id: UUID, body: MaterialAdoptRequest, db: Db, user: CurrentUser):
    ctx, ws = await context(db, scope, owner_id, user)
    await service.adopt(db, ctx, ws, body)
    await db.commit()
    return await service.bundle(db, ws)


@router.patch("/mode")
async def mode(scope: Scope, owner_id: UUID, body: MaterialModeRequest, db: Db, user: CurrentUser):
    ctx, ws = await context(db, scope, owner_id, user)
    await chat_attachments.require_writable(db, ctx)
    service.check_revision(ws, body.revision)
    ws.mode = body.mode
    service.touch(ws)
    await db.commit()
    return await service.bundle(db, ws)


@router.post("/review")
async def review(scope: Scope, owner_id: UUID, body: MaterialRevisionRequest, db: Db, user: CurrentUser):
    ctx, ws = await context(db, scope, owner_id, user)
    await chat_attachments.require_writable(db, ctx)
    service.check_revision(ws, body.revision)
    bundle = await service.bundle(db, ws)
    for material in bundle["materials"]:
        service.require_ready_material(material)
    ws.reviewed_revision = ws.revision
    await db.commit()
    return {
        "workspace": await service.bundle(db, ws),
        "conversation": await chat_attachments.conversation(db, ctx, user),
        "published": False,
    }


@router.post("/discard")
async def discard(scope: Scope, owner_id: UUID, body: MaterialRevisionRequest, db: Db, user: CurrentUser):
    ctx, ws = await context(db, scope, owner_id, user)
    await chat_attachments.require_writable(db, ctx)
    await service.discard_workspace(db, ws, body.revision)
    await db.commit()
    return await service.bundle(db, ws)


@router.get("/{material_id}")
async def detail(
    scope: Scope, owner_id: UUID, material_id: UUID, db: Db, user: CurrentUser, version: int | None = None
):
    _, ws = await context(db, scope, owner_id, user)
    row = await service.material_row(db, ws, material_id)
    result = service.material_payload(row, detail=True)
    if version is not None:
        saved = await db.scalar(
            select(MaterialVersion).where(MaterialVersion.material_id == row.id, MaterialVersion.revision == version)
        )
        if saved is None:
            raise HTTPException(404, "资料版本不存在")
        result.update(title=saved.title, role=saved.role, selected=saved.selected, blocks=saved.blocks_json)
        result["viewing_version"] = version
    result["conversation"] = await material_edit.conversation(db, row.id)
    await db.commit()
    return result


@router.patch("/{material_id}")
async def update(scope: Scope, owner_id: UUID, material_id: UUID, body: MaterialEditRequest, db: Db, user: CurrentUser):
    ctx, ws = await context(db, scope, owner_id, user)
    await chat_attachments.require_writable(db, ctx)
    row = await service.material_row(db, ws, material_id)
    await service.edit_material(db, ws, row, body)
    await db.commit()
    return service.material_payload(row, detail=True)


@router.post("/{material_id}/retry", status_code=202)
async def retry(
    scope: Scope, owner_id: UUID, material_id: UUID, body: MaterialRevisionRequest, db: Db, user: CurrentUser
):
    ctx, ws = await context(db, scope, owner_id, user)
    await chat_attachments.require_writable(db, ctx)
    row = await service.material_row(db, ws, material_id)
    service.check_revision(row, body.revision)
    if row.status not in {"failed", "cancelled"}:
        raise HTTPException(409, "该资料不需要重试")
    row.generation += 1
    await generation_jobs.reserve_attempt(
        db,
        user.id,
        "material",
        f"material:{row.id}:{row.generation}",
        context={"material_id": str(row.id), "generation": row.generation},
    )
    row.status, row.task_id, row.error_message = "queued", None, None
    service.touch(ws, row)
    await service.enqueue(db, row)
    await db.commit()
    return service.material_payload(row)


@router.post("/{material_id}/cancel")
async def cancel(
    scope: Scope, owner_id: UUID, material_id: UUID, body: MaterialRevisionRequest, db: Db, user: CurrentUser
):
    ctx, ws = await context(db, scope, owner_id, user)
    await chat_attachments.require_writable(db, ctx)
    row = await service.material_row(db, ws, material_id)
    service.check_revision(row, body.revision)
    task_id = row.task_id
    await generation_jobs.finish_resource(db, user.id, f"material:{row.id}:{row.generation}", cancelled=True)
    row.generation += 1
    row.status, row.stage, row.task_id = "cancelled", "cancelled", None
    service.touch(ws, row)
    await db.commit()
    if task_id:
        await background_jobs.cancel(task_id)
    return service.material_payload(row)


@router.post("/{material_id}/proposals/accept")
async def accept_proposals(
    scope: Scope, owner_id: UUID, material_id: UUID, body: AcceptMaterialProposals, db: Db, user: CurrentUser
):
    ctx, ws = await context(db, scope, owner_id, user)
    await chat_attachments.require_writable(db, ctx)
    row = await service.material_row(db, ws, material_id)
    await service.accept_proposals(db, ws, row, body)
    await db.commit()
    return await service.bundle(db, ws)


@router.post("/{material_id}/chat")
async def chat(scope: Scope, owner_id: UUID, material_id: UUID, body: MaterialChatRequest, db: Db, user: CurrentUser):
    ctx, ws = await context(db, scope, owner_id, user)
    await chat_attachments.require_writable(db, ctx)
    row = await service.material_row(db, ws, material_id)
    return await material_edit.chat(db, ws, row, body)


@router.get("/{material_id}/suggestions/{turn_id}")
async def suggestion(scope: Scope, owner_id: UUID, material_id: UUID, turn_id: UUID, db: Db, user: CurrentUser):
    _, ws = await context(db, scope, owner_id, user)
    await service.material_row(db, ws, material_id)
    turn = await db.scalar(
        select(MaterialEditTurn).where(MaterialEditTurn.id == turn_id, MaterialEditTurn.material_id == material_id)
    )
    if not turn:
        raise HTTPException(404, "修改建议不存在")
    material_edit.expire_turn(turn)
    await db.commit()
    return material_edit.turn_payload(turn, detail=True)


@router.post("/{material_id}/suggestions/{turn_id}/accept")
async def accept_suggestion(
    scope: Scope,
    owner_id: UUID,
    material_id: UUID,
    turn_id: UUID,
    body: MaterialRevisionRequest,
    db: Db,
    user: CurrentUser,
):
    ctx, ws = await context(db, scope, owner_id, user)
    await chat_attachments.require_writable(db, ctx)
    row = await service.material_row(db, ws, material_id)
    await material_edit.accept(db, ws, row, turn_id, body.revision)
    await db.commit()
    return service.material_payload(row, detail=True)
