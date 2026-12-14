"""Conversation edits stage a recoverable suggestion; acceptance uses the same revision CAS as typing."""

import copy
import json
from datetime import timedelta
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.clock import real_now as utcnow
from app.core.database import async_session_factory
from app.core.generation_context import use_generation_operation
from app.models.learning_material import LearningMaterial, MaterialEditTurn, MaterialWorkspace
from app.prompts.learning_material_prompts import MATERIAL_EDIT_PROMPT
from app.schemas.learning_material import MaterialBlock
from app.services.agent_runner import AgentRunner
from app.services.generation_jobs import generation_jobs
from app.services.learning_materials import (
    check_revision,
    lock_workspace_owner,
    material_row,
    points,
    touch,
    validate_blocks,
)
from app.services.model_resolver import resolve_ai_call


class BlockId(BaseModel):
    block_id: str = Field(min_length=1, max_length=100)


class RemoveBlocks(BaseModel):
    block_ids: list[str] = Field(min_length=1, max_length=100)


def turn_payload(turn: MaterialEditTurn, *, detail=False) -> dict:
    value = {
        "id": str(turn.id),
        "message": turn.user_message,
        "response": turn.assistant_message,
        "status": turn.status,
        "base_revision": turn.suggestion_revision,
    }
    if detail:
        value["blocks"] = turn.suggested_blocks
    return value


async def conversation(db, material_id: UUID) -> list[dict]:
    rows = list(
        (
            await db.scalars(
                select(MaterialEditTurn)
                .where(MaterialEditTurn.material_id == material_id)
                .order_by(MaterialEditTurn.created_at.desc())
                .limit(30)
            )
        ).all()
    )
    for row in rows:
        expire_turn(row)
    return [turn_payload(row) for row in reversed(rows)]


def expire_turn(row: MaterialEditTurn) -> None:
    if row.status == "generating" and row.created_at < utcnow() - timedelta(minutes=15):
        row.status, row.assistant_message = "failed", "这次调整已中断，正文未被覆盖，可以重试。"


async def chat(db, ws: MaterialWorkspace, row: LearningMaterial, body) -> dict:
    # The client knows the turn ID before the slow model call, so a lost response
    # can be recovered without creating another paid generation.
    if body.request_id:
        existing = await db.get(MaterialEditTurn, body.request_id)
        if existing:
            if (
                existing.material_id != row.id
                or existing.base_revision != body.revision
                or existing.user_message != body.message
            ):
                raise HTTPException(409, "这次修订请求已变化，请重新提交")
            return turn_payload(existing, detail=True)
    check_revision(row, body.revision)
    if row.status not in {"review", "failed", "cancelled"} or not row.blocks_json:
        raise HTTPException(409, "请等待资料分段整理完成后再调整内容")
    staged = {b["id"]: copy.deepcopy(b) for b in row.blocks_json}
    if set(body.block_ids) - staged.keys():
        raise HTTPException(422, "选中的资料段落已变化，请刷新后再试")
    allowed_kps = {p["id"] for p in await points(db, ws)}
    turn = MaterialEditTurn(material_id=row.id, base_revision=row.revision, user_message=body.message)
    if body.request_id:
        turn.id = body.request_id
    db.add(turn)
    touch(ws, row)
    await db.flush()
    identity, material_id, workspace_id, user_id, expected = turn.id, row.id, ws.id, ws.user_id, row.revision
    initial = [b for b in staged.values() if not body.block_ids or b["id"] in body.block_ids]
    supplied, used = [], 0
    for block in initial:
        cost = len(json.dumps(block, ensure_ascii=False))
        if used + cost > 18_000:
            continue
        supplied.append(block)
        used += cost
    operation = await generation_jobs.reserve_attempt(
        db,
        user_id,
        "material_edit",
        f"material-edit:{identity}",
        context={
            "turn_id": str(identity),
            "material_id": str(material_id),
            "outline_id": str(ws.outline_id) if ws.outline_id else None,
        },
    )
    await db.commit()
    try:
        with use_generation_operation(user_id=user_id, operation_id=operation.id):
            return await _generate_suggestion(
                db, row, identity, material_id, workspace_id, user_id, expected, staged, supplied, allowed_kps, body
            )
    except BaseException:
        await db.rollback()
        await generation_jobs.finish_resource(db, user_id, f"material-edit:{identity}", cancelled=True)
        await db.commit()
        raise


async def _generate_suggestion(
    db, row, identity, material_id, workspace_id, user_id, expected, staged, supplied, allowed_kps, body
):
    try:
        async with async_session_factory() as ai_db:
            resolved = await resolve_ai_call(ai_db, user_id, "material_normalize", temperature=0.2)
        runner = AgentRunner(
            client=resolved.client,
            model=resolved.model,
            enable_thinking=resolved.enable_thinking,
            stream=resolved.enable_thinking,
            enable_search=False,
            request_timeout=60,
            tool_error_feedback=lambda _name, error: error,
            max_tool_corrections=2,
            abort_on_tool_error=frozenset({"revise_material_block", "exclude_material_blocks"}),
        )

        async def read(params: BlockId) -> str:
            if params.block_id not in staged:
                return "段落不存在。"
            return json.dumps(staged[params.block_id], ensure_ascii=False)

        async def revise(params: MaterialBlock) -> str:
            patch = params.model_dump(mode="json", exclude_unset=True)
            if params.id not in staged:
                patch.update(source_ids=[], provenance="user", origin="用户补充")
            value = MaterialBlock.model_validate({**staged.get(params.id, {}), **patch})
            if {str(k) for k in value.kp_ids} - allowed_kps:
                raise ValueError("只能关联当前目标的知识点")
            staged[params.id] = value.model_dump(mode="json")
            return "修改建议已暂存，等待用户接受，尚未保存到资料正文。"

        async def exclude(params: RemoveBlocks) -> str:
            if set(params.block_ids) - staged.keys():
                raise ValueError("只能排除当前资料内的段落")
            for bid in params.block_ids:
                staged[bid] = {**staged[bid], "status": "excluded", "issue": "按用户要求暂不用于学习"}
            return "排除建议已暂存，尚未生效。"

        runner.register_tool("read_material_block", "Read a formatted block in this material draft.", BlockId, read)
        runner.register_tool(
            "revise_material_block",
            "Stage a block edit; omitted fields preserve the original. New IDs add user content.",
            MaterialBlock,
            revise,
        )
        runner.register_tool(
            "exclude_material_blocks",
            "Stage exclusion of explicit block IDs; preserve originals.",
            RemoveBlocks,
            exclude,
        )

        async def validate(_text):
            validate_blocks([MaterialBlock.model_validate(b) for b in staged.values()], row, allowed_kps)
            return None

        result = await runner.run(
            messages=[
                {"role": "system", "content": MATERIAL_EDIT_PROMPT},
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "request": body.message,
                            "blocks": supplied,
                            "block_index": [{"id": b["id"], "title": b["title"]} for b in staged.values()],
                            "allowed_knowledge_points": sorted(allowed_kps),
                        },
                        ensure_ascii=False,
                    ),
                },
            ],
            max_iterations=6,
            max_completion_rounds=1,
            completion_check=validate,
            strict_completion=True,
            temperature=resolved.temperature,
        )
        await db.rollback()
        await lock_workspace_owner(db, workspace_id)
        fresh_ws = await db.get(MaterialWorkspace, workspace_id, with_for_update=True)
        fresh_row = await material_row(db, fresh_ws, material_id)
        fresh_turn = await db.get(MaterialEditTurn, identity)
        check_revision(fresh_row, expected)
        suggestions = validate_blocks(
            [MaterialBlock.model_validate(b) for b in staged.values()],
            fresh_row,
            {p["id"] for p in await points(db, fresh_ws)},
        )
        fresh_turn.assistant_message = result.final_text.strip() or "已整理修改建议，请检查后接受。"
        fresh_turn.suggested_blocks = suggestions
        fresh_turn.status = "ready"
        await generation_jobs.finish_resource(db, user_id, f"material-edit:{identity}")
        touch(fresh_ws, fresh_row)
        fresh_turn.suggestion_revision = fresh_row.revision
        await db.commit()
        return turn_payload(fresh_turn, detail=True)
    except Exception:
        await db.rollback()
        async with async_session_factory() as failure_db:
            failed = await failure_db.get(MaterialEditTurn, identity, with_for_update=True)
            if failed:
                failed.status = "failed"
                failed.assistant_message = "这次调整未完成，正文未被覆盖，可以重试。"
                await failure_db.commit()
        raise


async def accept(db, ws: MaterialWorkspace, row: LearningMaterial, turn_id: UUID, revision: int) -> None:
    check_revision(row, revision)
    turn = await db.get(MaterialEditTurn, turn_id, with_for_update=True)
    if not turn or turn.material_id != row.id:
        raise HTTPException(404, "修改建议不存在")
    if turn.status == "accepted":
        return
    if turn.status != "ready" or turn.suggestion_revision != row.revision:
        raise HTTPException(409, "资料已更新，请重新生成修改建议，避免覆盖较新内容")
    row.blocks_json = validate_blocks(
        [MaterialBlock.model_validate(b) for b in turn.suggested_blocks], row, {p["id"] for p in await points(db, ws)}
    )
    turn.status = "accepted"
    touch(ws, row)
