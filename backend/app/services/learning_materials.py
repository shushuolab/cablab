"""Material ownership, editable workspaces and transactional publication."""

import copy
import hashlib
import re
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.guided_outline import GuidedOutlineDraft
from app.models.knowledge_point import KnowledgePoint
from app.models.learning_material import LearningMaterial, MaterialVersion, MaterialWorkspace
from app.models.outline import Outline
from app.schemas.learning_material import MaterialBlock
from app.services import background_jobs, chat_attachments
from app.services.attachment_processing import lock_attachment_owner
from app.services.background_jobs import MATERIAL_TASK
from app.services.generation_jobs import generation_jobs
from app.services.storage import get_storage_backend


async def workspace(db: AsyncSession, ctx, *, create: bool = True) -> MaterialWorkspace | None:
    await generation_jobs.lock(db, ctx.user_id)
    outline_id = ctx.outline_id
    draft_id = ctx.owner_id if ctx.scope == "guided" else None
    if ctx.scope == "edit":
        outline_id = ctx.owner_id
    elif ctx.scope == "card":
        outline_id = (await db.get(KnowledgePoint, ctx.owner_id)).outline_id
    elif ctx.scope == "lesson":
        from app.models.easy_lesson import EasyLesson

        outline_id = (await db.get(EasyLesson, ctx.owner_id)).outline_id
    elif ctx.scope == "dispute":
        from app.models.question import Question
        from app.models.response import Response

        question = await db.scalar(select(Question).join(Response).where(Response.id == ctx.parent.response_id))
        outline_id = question.outline_id if question else None
    if not draft_id and not outline_id:
        raise HTTPException(409, "该历史内容仅可使用临时附件，无法修改已删除的学习目标")
    if draft_id:
        await db.get(GuidedOutlineDraft, draft_id, with_for_update=True)
    if outline_id:
        from app.services.outline_edit import owned_outline

        await owned_outline(db, outline_id, ctx.user_id, lock=True)
    await lock_attachment_owner(db, draft_id or outline_id)
    condition = MaterialWorkspace.draft_id == draft_id if draft_id else MaterialWorkspace.outline_id == outline_id
    row = await db.scalar(select(MaterialWorkspace).where(condition).with_for_update())
    if row and row.user_id != ctx.user_id:
        raise HTTPException(404, "学习资料不存在")
    if row is None and create:
        row = MaterialWorkspace(user_id=ctx.user_id, draft_id=draft_id, outline_id=outline_id)
        db.add(row)
        await db.flush()
    return row


def check_revision(row, revision: int) -> None:
    if row.revision != revision:
        raise HTTPException(409, "内容已更新，你的修改尚未覆盖，请刷新后再确认")


def touch(ws: MaterialWorkspace, material: LearningMaterial | None = None) -> None:
    ws.revision += 1
    ws.dirty = True
    ws.reviewed_revision = None
    if material:
        material.revision += 1


async def draft_chapters(db: AsyncSession, ws: MaterialWorkspace) -> list[dict]:
    if ws.draft_id:
        draft = await db.get(GuidedOutlineDraft, ws.draft_id)
        return copy.deepcopy(draft.chapters_json or [])
    from app.services import outline_edit

    outline = await outline_edit.owned_outline(db, ws.outline_id, ws.user_id)
    edit = await outline_edit.get_edit(db, outline)
    return copy.deepcopy(edit.chapters)


async def points(db: AsyncSession, ws: MaterialWorkspace) -> list[dict]:
    return [
        {
            "id": p["id"],
            "title": p["title"],
            "chapter_number": i + 1,
            "targets": [str(t).strip()[:240] for t in p.get("question_context", {}).get("core_concepts", [])][:5],
        }
        for i, chapter in enumerate(await draft_chapters(db, ws))
        for p in chapter.get("knowledge_points", [])
    ]


def material_payload(row: LearningMaterial, *, detail: bool = False) -> dict:
    blocks = row.blocks_json or []
    pages = {match[1] for source in row.source_json or [] if (match := re.match(r"第 (\d+) 页", source["origin"]))}
    result = {
        "id": str(row.id),
        "attachment_id": str(row.attachment_id) if row.attachment_id else None,
        "title": row.title,
        "file_type": row.file_type,
        "page_count": len(pages) if row.file_type == "pdf" and pages else None,
        "source_url": row.source_url,
        "revision": row.revision,
        "published_revision": row.published_revision,
        "role": row.role,
        "selected": row.selected,
        "status": row.status,
        "stage": row.stage,
        "completed_units": row.completed_units,
        "total_units": row.total_units,
        "error_message": row.error_message,
        "block_count": len(blocks),
        "issue_count": sum(b["status"] == "needs_input" for b in blocks),
        "proposals": row.proposals_json or [],
        "bindings": [
            {"id": b["id"], "title": b["title"], "kp_ids": b["kp_ids"], "status": b["status"]} for b in blocks
        ],
    }
    if detail:
        result.update(blocks=blocks, sources=row.source_json or [])
    return result


async def bundle(db: AsyncSession, ws: MaterialWorkspace) -> dict:
    from app.models.background_job import BackgroundJob

    rows = list(
        (
            await db.scalars(
                select(LearningMaterial)
                .where(LearningMaterial.workspace_id == ws.id)
                .order_by(LearningMaterial.created_at)
            )
        ).all()
    )
    for row in rows:
        if row.task_id and row.status in {"queued", "processing"}:
            task = await db.get(BackgroundJob, row.task_id)
            if not task or task.status in {"failed", "expired", "cancelled"}:
                await generation_jobs.finish_resource(
                    db, ws.user_id, f"material:{row.id}:{row.generation}", cancelled=True
                )
                row.status, row.error_message = "failed", "整理任务已中断，已完成内容保留，可重试。"
    runtime_issues = []
    if ws.outline_id:
        from app.models.learning_material import MaterialEvidenceIssue
        from app.services.material_grounding import load_context

        issues = list(
            (
                await db.scalars(
                    select(MaterialEvidenceIssue)
                    .join(KnowledgePoint)
                    .where(
                        KnowledgePoint.outline_id == ws.outline_id,
                        MaterialEvidenceIssue.user_id == ws.user_id,
                    )
                )
            ).all()
        )
        for issue in issues:
            evidence = await load_context(db, ws.user_id, issue.kp_id)
            if evidence and issue.context_token == evidence.token:
                point = await db.get(KnowledgePoint, issue.kp_id)
                runtime_issues.append(
                    {
                        "kp_id": str(issue.kp_id),
                        "kp_title": point.title,
                        "target": issue.target_title,
                        "message": issue.message,
                    }
                )
    versions = (
        {
            (version.material_id, version.revision): version
            for version in (
                await db.execute(
                    select(
                        MaterialVersion.material_id,
                        MaterialVersion.revision,
                        MaterialVersion.selected,
                        MaterialVersion.role,
                    )
                    .join(
                        LearningMaterial,
                        (MaterialVersion.material_id == LearningMaterial.id)
                        & (MaterialVersion.revision == LearningMaterial.published_revision),
                    )
                    .where(LearningMaterial.workspace_id == ws.id)
                )
            ).all()
        }
        if rows
        else {}
    )
    materials = []
    for row in rows:
        payload = material_payload(row)
        saved = versions.get((row.id, row.published_revision))
        payload["published_selected"] = saved.selected if saved else False
        payload["published_role"] = saved.role if saved else None
        materials.append(payload)
    owner = await db.get(Outline, ws.outline_id) if ws.outline_id else await db.get(GuidedOutlineDraft, ws.draft_id)
    return {
        "runtime_issues": runtime_issues,
        "outline_id": str(ws.outline_id) if ws.outline_id else None,
        "title": owner.domain if owner else "学习资料",
        "id": str(ws.id),
        "revision": ws.revision,
        "mode": ws.mode,
        "published_mode": ws.published_mode,
        "dirty": ws.dirty,
        "reviewed": ws.reviewed_revision == ws.revision,
        "materials": materials,
        "knowledge_points": await points(db, ws),
    }


async def material_row(db: AsyncSession, ws: MaterialWorkspace, identity: UUID) -> LearningMaterial:
    row = await db.scalar(
        select(LearningMaterial)
        .where(LearningMaterial.id == identity, LearningMaterial.workspace_id == ws.id)
        .with_for_update()
    )
    if row is None:
        raise HTTPException(404, "学习资料不存在")
    return row


async def enqueue(db: AsyncSession, row: LearningMaterial) -> None:
    row.task_id = await background_jobs.enqueue(
        db,
        MATERIAL_TASK,
        {"material_id": str(row.id), "generation": row.generation},
        f"material:{row.id}:{row.generation}",
        background_jobs.utcnow() + timedelta(minutes=20),
    )


async def adopt(db: AsyncSession, ctx, ws: MaterialWorkspace, body) -> list[UUID]:
    check_revision(ws, body.revision)
    await chat_attachments.require_writable(db, ctx)
    existing = list((await db.scalars(select(LearningMaterial).where(LearningMaterial.workspace_id == ws.id))).all())
    lookup = {r.attachment_id: r for r in existing}
    selections = {s.attachment_id: s for s in body.sources}
    replacement = next((r for r in existing if r.id == body.replace_material_id), None)
    if body.replace_material_id and replacement is None:
        raise HTTPException(404, "待更新的资料不存在")

    if len(selections) != len(body.sources):
        raise HTTPException(422, "资料不能重复选择")
    if (
        len([r for r in existing if r.selected and r is not replacement and r.attachment_id not in selections])
        + len(selections)
        > 10
    ):
        raise HTTPException(409, "每个目标最多使用 10 份资料，请先移除不再使用的资料")
    tasks = []
    settings = get_settings()
    storage = get_storage_backend(settings.guided_file_oss_prefix)
    for fid, selection in selections.items():
        attachment = await chat_attachments.get_file(db, ctx, fid)
        if attachment.deleted_at or attachment.status != "ready":
            raise HTTPException(409, "请先等待附件理解完成，或重试失败的附件")
        if replacement and attachment.source_url and replacement.source_url != attachment.source_url:
            raise HTTPException(422, "重新读取仅能替换同一网页的正文快照")
        row = lookup.get(fid)
        if row is None:
            identity = uuid4()
            key = None
            if attachment.storage_key and not attachment.original_purged:
                with TemporaryDirectory(prefix="cablab-material-adopt-") as folder:
                    path = Path(folder) / "original"
                    await storage.download(attachment.storage_key, str(path))
                    data = path.read_bytes()
                    if attachment.sha256 and hashlib.sha256(data).hexdigest() != attachment.sha256:
                        raise HTTPException(409, "资料原件与上传版本不一致，请重新上传")
                    key = f"learning/{ws.id}/{identity}.{attachment.file_type}"
                    await storage.upload(key, data)
            row = LearningMaterial(
                id=identity,
                workspace_id=ws.id,
                attachment_id=fid,
                title=attachment.filename,
                file_type=attachment.file_type,
                storage_key=key,
                source_hash=attachment.sha256,
                source_url=attachment.source_url,
                generation=1,
                role=selection.role,
            )
            if not key:
                # Historical originals may already have been purged. Never invent page numbers.
                from app.services.attachment_processing import build_sections

                text = attachment.extracted_text or ""
                if not text.strip() or attachment.truncated:
                    raise HTTPException(409, "历史资料原件已清除或内容不完整，请重新上传后整理")
                row.source_json = [
                    {
                        "id": f"s{i + 1}",
                        "origin": f"历史提取文本 · 第 {i + 1} 节",
                        "kind": "text",
                        "text": text[s["start"] : s["end"]],
                        "cells": [],
                        "formulas": {},
                        "issue": None,
                    }
                    for i, s in enumerate(build_sections(text, 2500))
                ]
            db.add(row)
            tasks.append(identity)
        row.role, row.selected = selection.role, True
    if replacement:
        replacement.selected = False
        touch(ws, replacement)
    ws.mode = body.mode
    touch(ws)
    await db.flush()
    for identity in tasks:
        material = await db.get(LearningMaterial, identity)
        await enqueue(db, material)
        await generation_jobs.reserve_attempt(
            db,
            ctx.user_id,
            "material",
            f"material:{identity}:{material.generation}",
            context={"material_id": str(identity), "generation": material.generation},
        )
    return tasks


def validate_blocks(blocks: list[MaterialBlock], row: LearningMaterial, allowed_kps: set[str]) -> list[dict]:
    ids = [b.id for b in blocks]
    if len(set(ids)) != len(ids):
        raise HTTPException(422, "资料段落 ID 不能重复")
    sources = {s["id"]: s for s in row.source_json or []}
    old = {b["id"]: b for b in row.blocks_json or []}
    output = []
    total = 0
    for value in blocks:
        block = value.model_dump(mode="json")
        if set(block["source_ids"]) - sources.keys():
            raise HTTPException(422, "资料引用位置不存在")
        if set(block["kp_ids"]) - allowed_kps:
            raise HTTPException(422, "只能关联当前目标的知识点")
        if block["status"] == "pending":
            raise HTTPException(409, "整理中的段落暂不能提交，请等待完成")
        block["origin"] = "；".join(sources[s]["origin"] for s in block["source_ids"]) or "用户补充"
        if (
            block["status"] == "ready"
            and not block["text"].strip()
            and not any(cell.strip() for r in block["cells"] for cell in r)
        ):
            raise HTTPException(422, "采用的资料段落需要正文或表格内容")
        previous = old.get(block["id"])
        if previous and block["cells"] != previous.get("cells") and block["formulas"]:
            block["status"] = "needs_input"
            block["issue"] = "表格修改后，原公式缓存可能已失效；请核对公式结果后确认采用，或移除旧公式。"
        if not previous or any(
            block[k] != previous.get(k) for k in ("text", "cells", "formulas", "title", "source_ids", "kind")
        ):
            block["provenance"] = "user"
        else:
            block["provenance"] = previous.get("provenance", "source")
        total += len(block["text"]) + sum(len(cell) for cells in block["cells"] for cell in cells)
        output.append(block)
    if total > get_settings().guided_file_extract_max_chars:
        raise HTTPException(413, "编辑后的资料超出内容上限，请拆分整理")
    # Deleting an original segment is an explicit exclusion, never an invisible coverage gap.
    covered = {s for b in output for s in b["source_ids"]}
    for previous in old.values():
        if set(previous["source_ids"]) - covered:
            output.append({**previous, "status": "excluded", "issue": "用户移除该段，暂不用于学习"})
    return output


async def edit_material(db: AsyncSession, ws: MaterialWorkspace, row: LearningMaterial, body) -> None:
    check_revision(row, body.revision)
    if body.blocks is not None:
        if row.status not in {"review", "cancelled", "failed"}:
            raise HTTPException(409, "请等待当前分段整理完成后编辑，避免覆盖正在处理的内容")
        row.blocks_json = validate_blocks(body.blocks, row, {p["id"] for p in await points(db, ws)})
    for key in ("title", "role", "selected"):
        value = getattr(body, key)
        if value is not None:
            setattr(row, key, value)
    touch(ws, row)


def require_ready_material(material: dict) -> None:
    """Review and publication use the same usable-content and primary-scope checks."""
    if not material["selected"]:
        return
    title = material["title"]
    if material["status"] != "review" or material["issue_count"]:
        raise HTTPException(409, f"请先处理《{title}》中的资料问题，或停止使用这份资料")
    usable = [block for block in material["bindings"] if block["status"] == "ready"]
    if not usable:
        raise HTTPException(409, f"《{title}》暂无可用于学习的内容，请修订或停止使用这份资料")
    if material["role"] == "primary" and not any(block["kp_ids"] for block in usable):
        raise HTTPException(409, f"请为《{title}》的可用内容设置适用知识点")


async def publish(db: AsyncSession, ws: MaterialWorkspace, kp_ids: set[str]) -> None:
    if not ws.dirty:
        return
    if ws.reviewed_revision != ws.revision:
        raise HTTPException(409, "学习资料尚有未审阅的修改，请先检查并确认资料结果")
    rows = list(
        (
            await db.scalars(select(LearningMaterial).where(LearningMaterial.workspace_id == ws.id).with_for_update())
        ).all()
    )
    if ws.mode == "materials" and not any(r.selected for r in rows):
        raise HTTPException(409, "资料学习至少需要一份已整理的资料")
    for row in rows:
        blocks = copy.deepcopy(row.blocks_json)
        for block in blocks:
            block["kp_ids"] = [kid for kid in block["kp_ids"] if kid in kp_ids]
        require_ready_material({**material_payload(row), "bindings": blocks})
        if blocks != row.blocks_json:
            row.revision += 1
        row.blocks_json = blocks
        if row.published_revision == row.revision:
            continue
        db.add(
            MaterialVersion(
                material_id=row.id,
                revision=row.revision,
                title=row.title,
                role=row.role,
                selected=row.selected,
                source_hash=row.source_hash,
                blocks_json=blocks,
            )
        )
        row.published_revision = row.revision
    if ws.outline_id:
        from sqlalchemy import update

        from app.models.knowledge_card import KpKnowledgeCard

        await db.execute(
            update(KpKnowledgeCard)
            .where(KpKnowledgeCard.kp_id.in_([UUID(k) for k in kp_ids]))
            .values(
                status="pending",
                card_json=None,
                revision=KpKnowledgeCard.revision + 1,
            )
        )
    ws.published_mode, ws.dirty = ws.mode, False
    if ws.outline_id:
        outline = await db.get(Outline, ws.outline_id)
        outline.learning_preferences = {
            **(outline.learning_preferences or {}),
            "material_mode": ws.mode,
            "material_revision": ws.revision,
        }
    await db.flush()


async def publish_guided(db: AsyncSession, draft_id: UUID, outline: Outline) -> None:
    ws = await db.scalar(select(MaterialWorkspace).where(MaterialWorkspace.draft_id == draft_id).with_for_update())
    if ws:
        ws.draft_id, ws.outline_id = None, outline.id
        await publish(
            db,
            ws,
            {
                str(k)
                for k in (
                    await db.scalars(
                        select(KnowledgePoint.id).where(
                            KnowledgePoint.outline_id == outline.id, KnowledgePoint.removed_at.is_(None)
                        )
                    )
                ).all()
            },
        )


async def publish_outline(db: AsyncSession, outline_id: UUID) -> None:
    ws = await db.scalar(select(MaterialWorkspace).where(MaterialWorkspace.outline_id == outline_id).with_for_update())
    if ws:
        await publish(
            db,
            ws,
            {
                str(k)
                for k in (
                    await db.scalars(
                        select(KnowledgePoint.id).where(
                            KnowledgePoint.outline_id == outline_id, KnowledgePoint.removed_at.is_(None)
                        )
                    )
                ).all()
            },
        )


async def accept_proposals(db, ws: MaterialWorkspace, row: LearningMaterial, body) -> None:
    from app.schemas.outline_edit import SaveKnowledgePoint
    from app.services import outline_edit

    check_revision(row, body.revision)
    lookup = {p["id"]: p for p in row.proposals_json or []}
    if set(body.proposal_ids) - lookup.keys():
        raise HTTPException(422, "知识点建议不存在")
    chapters = await draft_chapters(db, ws)
    if not chapters:
        chapters = [
            {"title": "资料学习", "description": "根据选定资料学习", "knowledge_points": [], "kp_status": "completed"}
        ]
    proposals, blocks = copy.deepcopy(row.proposals_json), copy.deepcopy(row.blocks_json)
    for proposal in proposals:
        if proposal["id"] not in body.proposal_ids or proposal.get("accepted"):
            continue
        existing = next(
            (
                p
                for ch in chapters
                for p in ch["knowledge_points"]
                if p["title"].strip().casefold() == proposal["title"].strip().casefold()
            ),
            None,
        )
        if existing:
            kp_id = existing["id"]
        else:
            params = SaveKnowledgePoint(
                chapter_index=proposal["chapter_number"] - 1,
                **{
                    key: proposal[key]
                    for key in ("title", "description", "core_concepts", "key_terms", "common_misconceptions")
                },
            )
            try:
                chapters, result = outline_edit.save_proposed_point(chapters, params)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            kp_id = result["id"]
        for chapter in chapters:
            for point in chapter["knowledge_points"]:
                if point["id"] == kp_id:
                    point["material_accepted"] = True
        for block in blocks:
            if block["id"] in proposal["block_ids"] and kp_id not in block["kp_ids"]:
                block["kp_ids"].append(kp_id)
        proposal["accepted"], proposal["kp_id"] = True, kp_id
    if ws.draft_id:
        draft = await db.get(GuidedOutlineDraft, ws.draft_id, with_for_update=True)
        for chapter in chapters:
            chapter["kp_status"] = "completed"
            for index, point in enumerate(chapter["knowledge_points"]):
                point["order_index"] = index
        draft.chapters_json, draft.generation_status = chapters, "completed"
        draft.revision += 1
    else:
        outline = await outline_edit.owned_outline(db, ws.outline_id, ws.user_id)
        edit = await outline_edit.get_edit(db, outline)
        outline_edit.ensure_chat_idle(edit)
        edit.chapters, edit.revision = chapters, edit.revision + 1
    row.proposals_json, row.blocks_json = proposals, blocks
    touch(ws, row)


async def purge_workspace_objects(
    db: AsyncSession,
    *,
    outline_id: UUID | None = None,
    user_id: UUID | None = None,
    draft_ids: list[UUID] | None = None,
) -> None:
    statement = select(LearningMaterial).join(MaterialWorkspace)
    if outline_id:
        statement = statement.where(MaterialWorkspace.outline_id == outline_id)
    elif draft_ids:
        statement = statement.where(MaterialWorkspace.draft_id.in_(draft_ids))
    elif user_id:
        statement = statement.where(MaterialWorkspace.user_id == user_id)
    else:
        return
    from app.services.attachment_processing import queue_original_deletion

    for row in await db.scalars(statement):
        await queue_original_deletion(db, row.storage_key)


async def bind_generated_points(db, draft_id: UUID, points_data: list[dict]) -> None:
    from app.services.material_grounding import draft_reference

    ws = await db.scalar(select(MaterialWorkspace).where(MaterialWorkspace.draft_id == draft_id).with_for_update())
    if not ws:
        return
    rows = list((await db.scalars(select(LearningMaterial).where(LearningMaterial.workspace_id == ws.id))).all())
    for row in rows:
        changed, blocks = False, copy.deepcopy(row.blocks_json)
        for point in points_data:
            refs = set(point.get("material_references", []))
            for block in blocks:
                if draft_reference(row.id, block) in refs and point["id"] not in block["kp_ids"]:
                    block["kp_ids"].append(point["id"])
                    changed = True
        if changed:
            row.blocks_json = blocks
            touch(ws, row)


async def retain_material_points(db, draft_id: UUID, chapters: list[dict], old: list[dict]) -> None:
    """User-accepted source proposals are explicit edits, never silently regenerated away."""
    pinned = [
        (chapter, point)
        for chapter in old
        for point in chapter.get("knowledge_points", [])
        if point.get("material_accepted")
    ]
    for old_chapter, point in pinned:
        if any(p["id"] == point["id"] for chapter in chapters for p in chapter.get("knowledge_points", [])):
            continue
        chapter = next((c for c in chapters if c["title"] == old_chapter["title"]), None)
        if chapter is None:
            chapter = {**old_chapter, "knowledge_points": [], "kp_status": "completed"}
            chapters.append(chapter)
        chapter.setdefault("knowledge_points", []).append(copy.deepcopy(point))


async def discard_workspace(db, ws: MaterialWorkspace, revision: int) -> None:
    """Restore published snapshots without touching learning records or saved versions."""
    check_revision(ws, revision)
    rows = list(
        (
            await db.scalars(select(LearningMaterial).where(LearningMaterial.workspace_id == ws.id).with_for_update())
        ).all()
    )
    for row in rows:
        await generation_jobs.finish_resource(db, ws.user_id, f"material:{row.id}:{row.generation}", cancelled=True)
        row.generation += 1
        version = (
            await db.scalar(
                select(MaterialVersion).where(
                    MaterialVersion.material_id == row.id, MaterialVersion.revision == row.published_revision
                )
            )
            if row.published_revision is not None
            else None
        )
        if version:
            row.title, row.role, row.selected = version.title, version.role, version.selected
            row.blocks_json = copy.deepcopy(version.blocks_json)
            row.status, row.stage = "review", "review"
        else:
            row.selected = False
            if row.status in {"queued", "processing"}:
                row.status, row.stage = "cancelled", "cancelled"
        row.task_id = None
        row.revision += 1
    ws.mode = ws.published_mode
    touch(ws)
    # Restored data still uses a new monotonic draft revision; no existing receipt is reusable.


async def lock_workspace_owner(db, workspace_id: UUID) -> None:
    row = await db.get(MaterialWorkspace, workspace_id)
    if not row:
        raise HTTPException(409, "资料所属目标已删除")
    await generation_jobs.lock(db, row.user_id)
    if row.outline_id:
        from app.services.outline_edit import owned_outline

        await owned_outline(db, row.outline_id, row.user_id, lock=True)
    elif row.draft_id:
        await db.get(GuidedOutlineDraft, row.draft_id, with_for_update=True)
