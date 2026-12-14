"""AI 引导式创建学习目标 API 路由。

统一响应 GuidedBundleResponse(草稿快照 + 全部消息): 卡片内容永远渲染自草稿
当前状态, 消息 meta 只决定卡片锚点。卡片动作(depth/minutes/kp-note/
preferences)走 REST 直连；时长、题量、要求与偏好保存返回确定的结果，
不依赖额外 AI 回复。
"""

import logging
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import async_session_factory, get_db
from app.models.guided_outline import GuidedOutlineDraft, GuidedOutlineMessage
from app.models.user import User
from app.prompts.guided_outline_prompts import (
    GUIDED_FILE_DELETED_MESSAGE,
    GUIDED_FILE_NOTE_CLEARED_MESSAGE,
    GUIDED_FILE_NOTE_MESSAGE,
    GUIDED_FILES_UPLOADED_MESSAGE,
)
from app.schemas.agent_activity import AgentActivityResponse
from app.schemas.guided_outline import (
    GuidedBundleResponse,
    GuidedChatRequest,
    GuidedDepthRequest,
    GuidedFileDetailResponse,
    GuidedFileNoteRequest,
    GuidedFileSectionResponse,
    GuidedFilesNotifyRequest,
    GuidedGeneratePointsRequest,
    GuidedKpNoteRequest,
    GuidedLearningModeRequest,
    GuidedMinutesRequest,
    GuidedPreferencesRequest,
    GuidedQuestionCountRequest,
    GuidedRetryRequest,
    GuidedRetryTurnRequest,
)
from app.schemas.outline import OutlineFinalizeResponse
from app.schemas.plan import PlanResponse
from app.services import guided_files, outline_service
from app.services.agent_activity import get_activity, make_activity_key
from app.services.ai_call import AIResponseError
from app.services.generation_jobs import generation_jobs
from app.services.guided_outline_agent import GuidedTurnBusyError, run_agent_turn
from app.services.guided_outline_common import (
    append_message,
    build_bundle,
    get_active_draft,
    load_draft,
    load_messages,
    set_draft_daily_minutes,
    set_initial_question_count,
    turn_lock_name,
)
from app.services.guided_outline_generation import (
    retry_chapter_generation,
    start_outline_generation,
    update_draft_locked,
)
from app.services.guided_outline_service import (
    DraftClosedError,
    KpNotFoundError,
    apply_depth_choice,
    apply_kp_note,
    apply_learning_mode,
    apply_minutes_choice,
    apply_preferences,
    commit_guided_draft,
    ensure_confirm_card_revealed,
    recover_stale_generation,
    restart_draft,
    start_or_resume_draft,
)
from app.services.task_guard import serialized_action

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/outlines/guided", tags=["guided-outlines"])


async def _get_owned_draft(draft_id: UUID, user: User, db: AsyncSession) -> GuidedOutlineDraft:
    """验证草稿归属权, 返回草稿或抛出 404/403。"""
    draft = await load_draft(db, draft_id)
    if draft is None:
        raise HTTPException(status_code=404, detail="引导草稿不存在。")
    if draft.user_id != user.id:
        raise HTTPException(status_code=403, detail="无权访问该草稿。")
    return draft


def _require_active(draft: GuidedOutlineDraft) -> None:
    if draft.status != "active":
        raise HTTPException(status_code=409, detail="该草稿已结束。")


def _require_chat_idle(draft_id: UUID) -> None:
    if (
        outline_service._get_loop_lock(turn_lock_name(draft_id)).locked()
        or outline_service._get_loop_lock(f"request:{turn_lock_name(draft_id)}").locked()
    ):
        raise HTTPException(409, "上一轮对话仍在进行，请稍候")


async def _agent_reaction(draft_id: UUID, user_id: UUID) -> None:
    """卡片上的直接设置已由服务端校验保存，只推进相应确认卡。"""
    async with async_session_factory() as db:
        await ensure_confirm_card_revealed(db, draft_id)
        await db.commit()


@router.post("/start", response_model=GuidedBundleResponse)
async def start_guided_draft(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> GuidedBundleResponse:
    """开始或续聊引导草稿(每用户至多一条 active; 重进自动续聊)。"""
    try:
        draft = await start_or_resume_draft(db, user)
        await db.commit()
    except IntegrityError:
        # 并发创建竞态: 部分唯一索引拒绝后, 重查已存在的 active 草稿
        await db.rollback()
        draft = await get_active_draft(db, user.id)
        if draft is None:
            raise HTTPException(status_code=500, detail="引导草稿创建失败, 请重试。") from None
    fresh = await load_draft(db, draft.id)
    return await build_bundle(db, fresh)


@router.get("/{draft_id}", response_model=GuidedBundleResponse)
async def get_guided_draft(
    draft_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> GuidedBundleResponse:
    """轮询端点: 草稿快照 + 全部消息 + 文件素材(必要时先做重启恢复)。"""
    draft = await _get_owned_draft(draft_id, user, db)
    recovered = await recover_stale_generation(db, draft)
    recovered_files = await guided_files.recover_stale_files(db, draft)
    if recovered or recovered_files:
        await db.commit()
        draft = await load_draft(db, draft_id)
    return await build_bundle(db, draft)


@router.post("/{draft_id}/chat", response_model=GuidedBundleResponse)
@serialized_action("guided-turn", "draft_id")
async def guided_chat(
    draft_id: UUID,
    body: GuidedChatRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> GuidedBundleResponse:
    """发送一条对话消息并执行一轮引导 Agent。"""
    draft = await _get_owned_draft(draft_id, user, db)
    _require_active(draft)
    request_lock = outline_service._get_loop_lock(f"request:{turn_lock_name(draft_id)}")
    if request_lock.locked() or outline_service._get_loop_lock(turn_lock_name(draft_id)).locked():
        raise HTTPException(409, "上一轮对话仍在进行，请稍候")
    async with request_lock:
        previous = next(
            (m for m in await load_messages(db, draft_id) if (m.meta or {}).get("request_id") == str(body.request_id)),
            None,
        )
        if previous is not None:
            if previous.content != body.message:
                raise HTTPException(409, "请求内容已变化，请重新提交")
            return await build_bundle(db, draft)
        message_id = uuid4()

        async def append_turn(session, current):
            await generation_jobs.reserve(
                session,
                user.id,
                "guided_chat",
                f"guided-turn:{draft_id}:{message_id}",
                context={"draft_id": str(draft_id), "message_id": str(message_id), "content": body.message},
            )
            await append_message(
                session,
                current,
                "user",
                body.message,
                message_id=message_id,
                meta={
                    "request_id": str(body.request_id) if body.request_id else None,
                    "turn_status": "running",
                },
            )

        if not await update_draft_locked(draft_id, None, append_turn):
            raise HTTPException(409, "草稿已结束，请重新打开对话")
        await db.commit()
        try:
            await run_agent_turn(draft.id, user.id)
        except GuidedTurnBusyError:
            raise HTTPException(status_code=409, detail="上一轮对话仍在进行，请稍候") from None
        except AIResponseError as exc:
            raise HTTPException(502, "这次处理未完成，你的消息和已完成的修改已保留，请重试。") from exc
        message = await db.get(GuidedOutlineMessage, message_id, populate_existing=True)
        message.meta = {**(message.meta or {}), "turn_status": "succeeded"}
        await db.commit()

    # 确认卡不变量自愈: 模型可能口头承诺"卡在下方/已弹出"而漏调 offer_final_confirm
    # (线上已出现), 任何一轮对话结束后按服务端状态补发锚点, 幂等
    await ensure_confirm_card_revealed(db, draft.id)

    fresh = await load_draft(db, draft_id)
    return await build_bundle(db, fresh)


@router.post("/{draft_id}/retry-chat", response_model=GuidedBundleResponse)
@serialized_action("guided-turn", "draft_id")
async def retry_guided_chat(
    draft_id: UUID,
    body: GuidedRetryTurnRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> GuidedBundleResponse:
    draft = await _get_owned_draft(draft_id, user, db)
    _require_active(draft)
    lock = outline_service._get_loop_lock(f"request:{turn_lock_name(draft_id)}")
    if lock.locked() or outline_service._get_loop_lock(turn_lock_name(draft_id)).locked():
        raise HTTPException(409, "上一轮对话仍在进行，请稍候")
    async with lock:
        users = [m for m in await load_messages(db, draft_id) if m.role == "user"]
        if not users or users[-1].id != body.message_id:
            raise HTTPException(409, "对话已有更新，请查看最新消息")
        message = users[-1]
        if (message.meta or {}).get("turn_status") == "succeeded":
            return await build_bundle(db, draft)
        await db.commit()
        try:
            await run_agent_turn(draft_id, user.id)
        except AIResponseError as exc:
            raise HTTPException(502, "这次处理未完成，你的消息和已完成的修改已保留，请重试。") from exc
        await db.refresh(message)
        message.meta = {**(message.meta or {}), "turn_status": "succeeded"}
        await db.commit()
    return await build_bundle(db, await load_draft(db, draft_id))


@router.get("/{draft_id}/agent-activity", response_model=AgentActivityResponse)
async def guided_agent_activity(
    draft_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AgentActivityResponse:
    """查询引导对话回合中正在执行的活动 (前端回合进行中轮询)。

    activity 为 web_search / web_fetch / ai_notes / null; 前端映射为思考气泡旁
    文案 (正在查资料 / 正在分析网页内容 / 正在记录关键信息)。进程内内存态,
    读操作无副作用。
    """
    await _get_owned_draft(draft_id, user, db)
    return AgentActivityResponse(activity=get_activity(make_activity_key("guided", draft_id)))


# ---------------------------------------------------------------------------
# 文件素材(上传 / 通知 / 详情 / 备注 / 重试 / 删除)
# ---------------------------------------------------------------------------


@router.post("/{draft_id}/files", response_model=GuidedBundleResponse)
async def upload_guided_file(
    draft_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    file: Annotated[UploadFile, File()],
) -> GuidedBundleResponse:
    """上传单个文件素材: 校验 + 落存储 + 落行, commit 后立即派发理解任务。

    不追加消息、不触发 AI 回应 — 前端一批上传完成后调 files-notify 统一入对话。
    """
    draft = await _get_owned_draft(draft_id, user, db)
    _require_active(draft)
    try:
        row = await guided_files.save_uploaded_file(db, draft, user.id, file)
        await db.commit()
    except guided_files.GuidedFileError as e:
        await db.rollback()
        raise HTTPException(status_code=400, detail=str(e)) from e
    except HTTPException:
        raise
    except Exception:
        await db.rollback()
        logger.exception("文件素材上传失败: draft=%s", draft_id)
        raise HTTPException(status_code=500, detail="文件上传失败, 请重试。") from None

    guided_files.dispatch_file_processing(row.id, draft.id, user.id)
    fresh = await load_draft(db, draft_id)
    return await build_bundle(db, fresh)


@router.post("/{draft_id}/files-notify", response_model=GuidedBundleResponse)
async def notify_guided_files(
    draft_id: UUID,
    body: GuidedFilesNotifyRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> GuidedBundleResponse:
    """一批文件上传完成: 追加可见用户消息(锚定文件清单卡) + 自动一轮 AI 回应。"""
    draft = await _get_owned_draft(draft_id, user, db)
    _require_active(draft)
    rows = []
    for fid in body.file_ids:
        row = await guided_files.load_draft_file(db, draft.id, fid)
        if row is not None:
            rows.append(row)
    if not rows:
        raise HTTPException(status_code=404, detail="文件不存在。")
    names = "、".join(f"《{r.filename}》" for r in rows)
    await append_message(
        db,
        draft,
        "user",
        GUIDED_FILES_UPLOADED_MESSAGE.format(n=len(rows), names=names),
        meta={"card": "files", "attachment_ids": [str(row.id) for row in rows]},
    )
    await db.commit()

    await _agent_reaction(draft.id, user.id)

    fresh = await load_draft(db, draft_id)
    return await build_bundle(db, fresh)


@router.get("/{draft_id}/files/{file_id}", response_model=GuidedFileDetailResponse)
async def get_guided_file_detail(
    draft_id: UUID,
    file_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> GuidedFileDetailResponse:
    """文件素材详情(底部弹层数据源): 消化摘要原文 + 元信息 + 分节索引。"""
    draft = await _get_owned_draft(draft_id, user, db)
    row = await guided_files.load_draft_file(db, draft.id, file_id)
    if row is None:
        raise HTTPException(status_code=404, detail="文件不存在。")
    return GuidedFileDetailResponse(
        id=row.id,
        filename=row.filename,
        file_type=row.file_type,
        size_bytes=row.size_bytes,
        status=row.status,
        error_message=row.error_message,
        digest=row.digest,
        digest_summary=row.digest_summary,
        user_note=row.user_note,
        char_count=row.char_count,
        truncated=row.truncated,
        sections=[
            GuidedFileSectionResponse(index=s.get("index", i), label=s.get("label", ""))
            for i, s in enumerate(row.sections_json or [])
        ],
        created_at=row.created_at,
    )


@router.post("/{draft_id}/files/{file_id}/note", response_model=GuidedBundleResponse)
async def set_guided_file_note(
    draft_id: UUID,
    file_id: UUID,
    body: GuidedFileNoteRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> GuidedBundleResponse:
    """素材补充说明(镜像知识点期望配方): 写入 + 可见消息 + AI 回应。"""
    draft = await _get_owned_draft(draft_id, user, db)
    _require_active(draft)
    try:
        row = await guided_files.set_file_note(db, draft.id, file_id, body.note)
    except LookupError as e:
        raise HTTPException(status_code=404, detail="文件不存在。") from e
    text = (
        GUIDED_FILE_NOTE_MESSAGE.format(name=row.filename, note=row.user_note)
        if row.user_note
        else GUIDED_FILE_NOTE_CLEARED_MESSAGE.format(name=row.filename)
    )
    await append_message(db, draft, "user", text)
    await db.commit()

    await _agent_reaction(draft.id, user.id)

    fresh = await load_draft(db, draft_id)
    return await build_bundle(db, fresh)


@router.post("/{draft_id}/files/{file_id}/retry", response_model=GuidedBundleResponse)
async def retry_guided_file(
    draft_id: UUID,
    file_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> GuidedBundleResponse:
    """重试理解失败的文件(重置状态并重新派发; 不追加消息、不触发 AI 回应)。"""
    draft = await _get_owned_draft(draft_id, user, db)
    _require_active(draft)
    try:
        row = await guided_files.retry_file(db, draft.id, file_id)
        await db.commit()
    except LookupError as e:
        raise HTTPException(status_code=404, detail="文件不存在。") from e
    except guided_files.GuidedFileError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    guided_files.dispatch_file_processing(row.id, draft.id, user.id)
    fresh = await load_draft(db, draft_id)
    return await build_bundle(db, fresh)


@router.delete("/{draft_id}/files/{file_id}", response_model=GuidedBundleResponse)
async def delete_guided_file(
    draft_id: UUID,
    file_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> GuidedBundleResponse:
    """删除素材内容并保留历史标记，兼容旧客户端返回结构。"""
    draft = await _get_owned_draft(draft_id, user, db)
    _require_active(draft)
    try:
        filename = await guided_files.delete_file(db, draft.id, file_id)
    except LookupError as e:
        raise HTTPException(status_code=404, detail="文件不存在。") from e
    await append_message(db, draft, "user", GUIDED_FILE_DELETED_MESSAGE.format(name=filename))
    await db.commit()

    fresh = await load_draft(db, draft_id)
    return await build_bundle(db, fresh)


@router.post("/{draft_id}/depth", response_model=GuidedBundleResponse)
async def pick_guided_depth(
    draft_id: UUID,
    body: GuidedDepthRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> GuidedBundleResponse:
    """深度卡片选择: 写入 + 可见消息 + 备注检查点 + 确定性启动大纲生成 + AI 回应。"""
    draft = await _get_owned_draft(draft_id, user, db)
    _require_active(draft)
    _require_chat_idle(draft_id)

    unchanged = False

    async def choose_depth(session, current):
        nonlocal unchanged
        if current.depth_type == body.depth_type and current.generation_status != "idle":
            unchanged = True
            return
        if current.generation_status in ("generating", "revising"):
            raise HTTPException(409, "正在整理章节，请完成后再调整")
        await apply_depth_choice(session, current, body.depth_type)

    try:
        if not await update_draft_locked(draft_id, None, choose_depth):
            raise HTTPException(409, "草稿已结束，请重新打开对话")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    await db.commit()

    if not unchanged:
        await start_outline_generation(draft.id, user.id)

    fresh = await load_draft(db, draft_id)
    return await build_bundle(db, fresh)


@router.post("/{draft_id}/minutes", response_model=GuidedBundleResponse)
async def pick_guided_minutes(
    draft_id: UUID,
    body: GuidedMinutesRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    silent: bool = False,
) -> GuidedBundleResponse:
    """时长选择后展示首次题量建议; 等用户回应再进入 Agent 调整与最终确认。"""
    draft = await _get_owned_draft(draft_id, user, db)
    _require_active(draft)
    _require_chat_idle(draft_id)

    async def choose_minutes(session, current):
        if silent:
            await set_draft_daily_minutes(session, current, body.daily_minutes, silent=True)
        else:
            await apply_minutes_choice(session, current, body.daily_minutes)

    if not await update_draft_locked(draft_id, None, choose_minutes):
        raise HTTPException(409, "草稿已结束，请重新打开对话")
    await db.commit()

    fresh = await load_draft(db, draft_id)
    return await build_bundle(db, fresh)


@router.post("/{draft_id}/kp-note", response_model=GuidedBundleResponse)
async def set_guided_kp_note(
    draft_id: UUID,
    body: GuidedKpNoteRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> GuidedBundleResponse:
    """保存知识点学习要求，并返回确定的保存结果。"""
    draft = await _get_owned_draft(draft_id, user, db)
    _require_active(draft)
    _require_chat_idle(draft_id)
    try:
        await apply_kp_note(draft.id, body.kp_id, body.user_note)
    except KpNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except DraftClosedError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e

    fresh = await load_draft(db, draft_id)
    return await build_bundle(db, fresh)


@router.post("/{draft_id}/preferences", response_model=GuidedBundleResponse)
async def save_guided_preferences(
    draft_id: UUID,
    body: GuidedPreferencesRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    silent: bool = False,
) -> GuidedBundleResponse:
    """整体覆盖学习偏好(确认卡编辑器): 草稿锁内写入 + 可见消息 + AI 回应。"""
    draft = await _get_owned_draft(draft_id, user, db)
    _require_active(draft)
    _require_chat_idle(draft_id)
    try:
        await apply_preferences(draft.id, body, silent=silent)
    except DraftClosedError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e

    fresh = await load_draft(db, draft_id)
    return await build_bundle(db, fresh)


@router.post("/{draft_id}/learning-mode", response_model=GuidedBundleResponse)
async def save_guided_learning_mode(
    draft_id: UUID,
    body: GuidedLearningModeRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> GuidedBundleResponse:
    """直接保存学习顺序, 不追加消息或调用 AI。"""
    draft = await _get_owned_draft(draft_id, user, db)
    _require_active(draft)
    _require_chat_idle(draft_id)
    try:
        await apply_learning_mode(draft.id, body.learning_mode)
    except DraftClosedError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e

    fresh = await load_draft(db, draft_id)
    return await build_bundle(db, fresh)


@router.post("/{draft_id}/initial-question-count", response_model=GuidedBundleResponse)
async def pick_initial_count(
    draft_id: UUID,
    body: GuidedQuestionCountRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> GuidedBundleResponse:
    draft = await _get_owned_draft(draft_id, user, db)
    _require_active(draft)
    if (
        outline_service._get_loop_lock(turn_lock_name(draft_id)).locked()
        or outline_service._get_loop_lock(f"request:{turn_lock_name(draft_id)}").locked()
    ):
        raise HTTPException(409, "上一轮对话仍在进行，请稍候")

    async def save_count(session, current):
        await set_initial_question_count(session, current, body.count)
        await append_message(session, current, "user", f"首次安排 {body.count} 题")

    try:
        if not await update_draft_locked(draft_id, None, save_count):
            raise HTTPException(409, "草稿已结束，请重新打开对话")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return await build_bundle(db, await load_draft(db, draft_id))


@router.post("/{draft_id}/generate-points", response_model=GuidedBundleResponse)
async def generate_guided_points(
    draft_id: UUID,
    body: GuidedGeneratePointsRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> GuidedBundleResponse:
    draft = await _get_owned_draft(draft_id, user, db)
    _require_active(draft)
    if draft.revision != body.revision:
        raise HTTPException(409, "章节已更新，请重新确认")
    if draft.generation_status != "awaiting_confirmation":
        raise HTTPException(409, "当前无需生成知识点")
    await retry_chapter_generation(draft_id, user.id)
    return await build_bundle(db, await load_draft(db, draft_id))


@router.post("/{draft_id}/retry-generation", response_model=GuidedBundleResponse)
async def retry_guided_generation(
    draft_id: UUID,
    body: GuidedRetryRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> GuidedBundleResponse:
    """重试失败/中断的生成(整份或单章); 不追加消息、不触发 AI 回应。"""
    draft = await _get_owned_draft(draft_id, user, db)
    _require_active(draft)
    chapters = draft.chapters_json or []
    has_failure = draft.generation_status == "failed" or any(ch.get("kp_status") == "failed" for ch in chapters)
    if not has_failure:
        raise HTTPException(status_code=409, detail="当前没有失败的生成任务。")
    if body.chapter_index is not None and body.chapter_index >= len(chapters):
        raise HTTPException(status_code=404, detail="章节不存在。")

    ok = await retry_chapter_generation(draft.id, user.id, body.chapter_index)
    if not ok:
        raise HTTPException(status_code=409, detail="当前没有可重试的章节。")

    fresh = await load_draft(db, draft_id)
    return await build_bundle(db, fresh)


@router.post("/{draft_id}/restart", response_model=GuidedBundleResponse)
async def restart_guided_draft(
    draft_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> GuidedBundleResponse:
    """新方案: 放弃当前草稿(旧进度直接丢弃)并开启全新对话。"""
    draft = await _get_owned_draft(draft_id, user, db)
    _require_active(draft)
    try:
        new_draft = await restart_draft(db, user)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        new_draft = await get_active_draft(db, user.id)
        if new_draft is None:
            raise HTTPException(status_code=500, detail="引导草稿重开失败, 请重试。") from None
    fresh = await load_draft(db, new_draft.id)
    return await build_bundle(db, fresh)


@router.post("/{draft_id}/commit", response_model=OutlineFinalizeResponse)
async def commit_guided(
    draft_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> OutlineFinalizeResponse:
    """在同一事务中保存学习目标、知识点和计划。"""
    draft = await _get_owned_draft(draft_id, user, db)
    try:
        outline, plan = await commit_guided_draft(db, draft.id, user.id)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    await db.commit()
    await db.refresh(outline)
    await db.refresh(plan)
    kps = await outline_service.get_kps_for_outline(db, outline.id)
    return OutlineFinalizeResponse(
        outline=outline_service.build_outline_response(outline, kps),
        plan=PlanResponse.model_validate(plan),
    )
