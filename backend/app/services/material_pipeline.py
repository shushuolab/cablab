"""Server-only execution jobs; every checkpoint uses the existing lease fence."""

import asyncio
import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

from fastapi import HTTPException

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.models.background_job import BackgroundJob
from app.models.learning_material import LearningMaterial, MaterialWorkspace
from app.prompts.learning_material_prompts import NORMALIZE_MATERIAL_PROMPT
from app.schemas.learning_material import MaterialTaskRequest, NormalizeMaterialChunk
from app.services import background_jobs
from app.services.agent_runner import AgentError, AgentRunner
from app.services.generation_jobs import generation_jobs
from app.services.learning_materials import lock_workspace_owner, points, touch
from app.services.material_extraction import extract_segments, source_block
from app.services.model_resolver import resolve_ai_call
from app.services.storage import get_storage_backend


async def locked_material(db, request: MaterialTaskRequest, task_id: UUID):
    row = await db.get(LearningMaterial, request.material_id)
    if row is None:
        raise HTTPException(409, "资料已删除")
    await lock_workspace_owner(db, row.workspace_id)
    ws = await db.get(MaterialWorkspace, row.workspace_id, with_for_update=True)
    await db.refresh(row, with_for_update=True)
    if row.generation != request.generation or row.task_id != task_id or row.status not in ("queued", "processing"):
        raise HTTPException(409, "资料整理版本已失效")
    row.task_id = task_id
    return ws, row


def batches(segments: list[dict]) -> list[list[dict]]:
    output, current, size = [], [], 0
    for segment in segments:
        length = len(json.dumps(segment, ensure_ascii=False))
        if current and (size + length > 16_000 or len(current) >= 50):
            output.append(current)
            current, size = [], 0
        current.append(segment)
        size += length
    if current:
        output.append(current)
    return output


async def annotate_chunk(
    db, user_id: UUID, source: list[dict], known_points: list[dict], *, all_sources: list[dict] | None = None
) -> NormalizeMaterialChunk:
    allowed_sources = {s["id"] for s in source}
    allowed_kps = {p["id"] for p in known_points}
    target_names = {target for point in known_points for target in point["targets"]}
    result = None
    resolved = await resolve_ai_call(db, user_id, "material_normalize", temperature=0.1)
    runner = AgentRunner(
        client=resolved.client,
        model=resolved.model,
        enable_thinking=resolved.enable_thinking,
        stream=resolved.enable_thinking,
        enable_search=False,
        request_timeout=60,
        tool_error_feedback=lambda _name, error: error,
        max_tool_corrections=2,
        abort_on_tool_error=frozenset({"submit_material_chunk"}),
    )

    async def submit(value: NormalizeMaterialChunk) -> str:
        nonlocal result
        ids = [b.source_id for b in value.blocks]
        if len(ids) != len(set(ids)) or set(ids) != allowed_sources:
            raise ValueError(f"每个来源恰好提交一次；缺失：{sorted(allowed_sources - set(ids))}")
        for block in value.blocks:
            if {str(k) for k in block.kp_ids} - allowed_kps:
                raise ValueError("知识点 ID 不属于当前目标")
            if set(block.target_names) - target_names:
                raise ValueError("考点文字必须来自给定知识点")
        for proposal in value.proposals:
            if set(proposal.block_ids) - allowed_sources:
                raise ValueError("新增知识点只能引用本批已读取资料")
        result = value
        return "本批资料标注已校验并暂存。"

    from pydantic import BaseModel, Field

    class ReadSource(BaseModel):
        source_id: str = Field(max_length=100)

    class SearchSource(BaseModel):
        query: str = Field(min_length=1, max_length=200)

    source_lookup = {s["id"]: s for s in (all_sources or source)}

    async def read_source(params: ReadSource) -> str:
        return json.dumps(source_lookup.get(params.source_id, {"error": "资料分段不存在"}), ensure_ascii=False)

    async def search_source(params: SearchSource) -> str:
        query = params.query.casefold()
        terms = {query[i : i + 2] for i in range(max(1, len(query) - 1))}
        ranked = sorted(
            source_lookup.values(),
            key=lambda s: sum(term in json.dumps(s, ensure_ascii=False).casefold() for term in terms),
            reverse=True,
        )
        return json.dumps(ranked[:5], ensure_ascii=False)

    runner.register_tool(
        "read_material_source", "Read any already-extracted segment in this document.", ReadSource, read_source
    )
    runner.register_tool(
        "search_material_source",
        "Find related passages in this document to check context and contradictions.",
        SearchSource,
        search_source,
    )
    runner.register_tool(
        "submit_material_chunk",
        "Submit complete annotations and optional proposed knowledge points.",
        NormalizeMaterialChunk,
        submit,
    )

    async def check(_text):
        return None if result else ["请调用 submit_material_chunk 提交完整标注，不能只在正文中说明完成。"]

    await runner.run(
        messages=[
            {"role": "system", "content": NORMALIZE_MATERIAL_PROMPT},
            {
                "role": "user",
                "content": json.dumps({"knowledge_points": known_points, "source_data": source}, ensure_ascii=False),
            },
        ],
        max_iterations=6,
        temperature=resolved.temperature,
        completion_check=check,
        max_completion_rounds=2,
        strict_completion=True,
        stop_when=lambda: result is not None,
    )
    if result is None:
        raise AgentError("资料标注没有通过最终校验")
    return result


async def _normalize_material(job: BackgroundJob) -> dict:
    request = MaterialTaskRequest.model_validate(job.payload)
    async with async_session_factory() as db:
        attempt = await background_jobs.active(db, job.id)
        ws, row = await locked_material(db, request, job.id)
        if (attempt.checkpoint or {}).get("inflight"):
            raise AgentError("上次模型调用的响应未确认，请手动重试；没有重复调用模型。")
        row.status, row.stage = "processing", "extracting"
        original = copy.deepcopy(row.source_json)
        storage_key, file_type, user_id = row.storage_key, row.file_type, ws.user_id
        await db.commit()
    if original is None:
        settings = get_settings()
        if not storage_key:
            raise AgentError("资料原件不可用，请重新上传")
        with TemporaryDirectory(prefix="cablab-material-extract-") as folder:
            path = Path(folder) / f"source.{file_type}"
            await get_storage_backend(settings.guided_file_oss_prefix).download(storage_key, str(path))
            original = await asyncio.to_thread(
                extract_segments, path, file_type, settings.guided_file_extract_max_chars, settings.material_max_cells
            )
        async with async_session_factory() as db:
            await background_jobs.active(db, job.id)
            ws, row = await locked_material(db, request, job.id)
            row.source_json = original
            row.blocks_json = [source_block(s) for s in original]
            row.total_units = len(original)
            row.stage = "organizing"
            touch(ws, row)
            await db.commit()
    else:
        async with async_session_factory() as db:
            ws, row = await locked_material(db, request, job.id)
            if not row.blocks_json:
                row.blocks_json = [source_block(s) for s in original]
            row.total_units = len(original)
            await db.commit()
    async with async_session_factory() as db:
        ws, row = await locked_material(db, request, job.id)
        pending = {b["id"] for b in row.blocks_json if b["status"] == "pending"}
        known_points = await points(db, ws)
    for chunk in batches([s for s in original if s["id"] in pending]):
        batch_ids = [s["id"] for s in chunk]
        async with async_session_factory() as db:
            attempt = await background_jobs.active(db, job.id)
            ws, row = await locked_material(db, request, job.id)
            attempt.checkpoint = {"inflight": batch_ids}
            row.stage = "organizing"
            await db.commit()
        # No material/user/outline locks held during a paid model call.
        async with async_session_factory() as ai_db:
            annotations = await annotate_chunk(ai_db, user_id, chunk, known_points, all_sources=original)
        async with async_session_factory() as db:
            attempt = await background_jobs.active(db, job.id)
            ws, row = await locked_material(db, request, job.id)
            annotation_map = {a.source_id: a for a in annotations.blocks}
            blocks = copy.deepcopy(row.blocks_json)
            for block in blocks:
                annotation = annotation_map.get(block["id"])
                if not annotation or block["provenance"] == "user" or block["status"] != "pending":
                    continue
                block.update(
                    title=annotation.title or block["title"],
                    kp_ids=[str(k) for k in annotation.kp_ids],
                    target_names=annotation.target_names,
                    issue=annotation.issue or annotation.excluded_reason,
                    status="needs_input" if annotation.issue else "excluded" if annotation.excluded_reason else "ready",
                )
            row.blocks_json = blocks
            proposals = copy.deepcopy(row.proposals_json or [])
            titles = {p["title"].strip().casefold() for p in proposals}
            for proposal in annotations.proposals:
                if proposal.title.strip().casefold() not in titles and len(proposals) < 30:
                    proposals.append({"id": str(uuid4()), **proposal.model_dump(mode="json"), "accepted": False})
                    titles.add(proposal.title.strip().casefold())
            row.proposals_json = proposals
            row.completed_units = sum(b["status"] != "pending" for b in blocks)
            attempt.checkpoint = {"inflight": None, "completed_units": row.completed_units}
            touch(ws, row)
            await db.commit()
    return {**request.model_dump(mode="json"), "complete": True}


async def accept_material_result(db, task, result: dict) -> None:
    if result.get("complete") is not True:
        raise HTTPException(422, "资料任务没有完整完成")
    request = MaterialTaskRequest.model_validate(task.payload)
    ws, row = await locked_material(db, request, task.id)
    if any(b["status"] == "pending" for b in row.blocks_json) or not row.blocks_json:
        raise HTTPException(422, "资料整理未覆盖全部选定内容")
    source_ids = {s["id"] for s in row.source_json or []}
    if source_ids - {sid for b in row.blocks_json for sid in b["source_ids"]}:
        raise HTTPException(422, "资料整理存在未覆盖来源")
    row.status, row.stage, row.error_message = "review", "review", None
    row.completed_units = row.total_units
    touch(ws, row)
    await generation_jobs.finish_resource(db, ws.user_id, f"material:{row.id}:{request.generation}")


async def mark_failed(job: BackgroundJob, message: str) -> None:
    request = MaterialTaskRequest.model_validate(job.payload)
    async with async_session_factory() as db:
        try:
            ws, row = await locked_material(db, request, job.id)
        except HTTPException:
            return
        row.status, row.error_message = "failed", message[:500]
        await generation_jobs.finish_resource(db, ws.user_id, f"material:{row.id}:{request.generation}", cancelled=True)
        touch(ws, row)
        await db.commit()


async def normalize_material(job: BackgroundJob) -> dict:
    request = MaterialTaskRequest.model_validate(job.payload)
    async with async_session_factory() as db:
        row = await db.get(LearningMaterial, request.material_id)
        if row is None:
            raise HTTPException(409, "资料已删除")
        owner = await db.get(MaterialWorkspace, row.workspace_id)
        user_id = owner.user_id
    async with generation_jobs.active_resource(user_id, f"material:{request.material_id}:{request.generation}"):
        return await _normalize_material(job)
