"""引导草稿在确认时一次性保存学习目标、知识点和计划。"""

import copy
import logging
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import now
from app.core.config import get_settings
from app.models.guided_outline import GuidedDraftFile, GuidedOutlineDraft
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.user import User
from app.prompts.guided_outline_prompts import (
    GUIDED_COMMIT_SUCCESS_MESSAGE,
    GUIDED_CONFIRM_CARD_MESSAGE,
    GUIDED_INTRO_MESSAGE,
)
from app.schemas.guided_outline import GuidedPreferencesRequest
from app.schemas.outline import OutlineStatus
from app.services import plan_service
from app.services.ai_tracing import traced_resource
from app.services.chapter_tasks import release_pending
from app.services.generation_jobs import generation_jobs
from app.services.guided_files import (
    cancel_file_tasks,
    purge_files_for_drafts,
    purge_files_for_user,
    queue_original_deletion,
    recover_stale_files,
)
from app.services.guided_outline_common import (
    append_message,
    apply_kp_note_to_chapters,
    get_active_draft,
    initial_question_preview,
    last_minutes_change_seq,
    load_draft,
    load_messages,
    normalize_ai_notes,
    set_draft_daily_minutes,
)
from app.services.guided_outline_generation import cancel_draft_tasks, has_live_tasks, update_draft_locked
from app.services.kp_references import normalize_reference_links

logger = logging.getLogger(__name__)

# 服务重启导致生成中断时, 章节上展示的恢复提示(对齐自由输入的文案先例)
_RECOVERY_ERROR = "服务重启, 生成任务已中断, 请点击重试。"
_ORPHAN_ERROR = "生成任务已被中断, 请点击重试。"


class DraftClosedError(ValueError):
    """草稿已 committed/abandoned, 不接受进一步写操作(路由映射 409)。"""


class KpNotFoundError(ValueError):
    """目标知识点不在草稿章节中(路由映射 404)。"""


# ---------------------------------------------------------------------------
# 生命周期
# ---------------------------------------------------------------------------


async def start_or_resume_draft(db: AsyncSession, user: User) -> GuidedOutlineDraft:
    """返回用户唯一进行中的引导草稿(无则创建并附开场白)。

    并发创建竞态由部分唯一索引 uq_guided_drafts_active_user 兜底,
    调用方捕获 IntegrityError 后重查即可。
    """
    draft = await get_active_draft(db, user.id)
    if draft is not None:
        recovered = await recover_stale_generation(db, draft)
        recovered_files = await recover_stale_files(db, draft)
        if recovered or recovered_files:
            await db.flush()
        return draft

    draft = GuidedOutlineDraft(user_id=user.id, status="active", revision=0)
    db.add(draft)
    await db.flush()
    await append_message(db, draft, "ai", GUIDED_INTRO_MESSAGE)
    logger.info("引导草稿已创建: draft=%s, user=%s", draft.id, user.id)
    return draft


async def restart_draft(db: AsyncSession, user: User) -> GuidedOutlineDraft:
    """放弃当前草稿并重开；已交付内容保留用量，未交付预留退回。"""
    await generation_jobs.lock(db, user.id)
    old = await get_active_draft(db, user.id)
    if old is not None:
        await cancel_draft_tasks(old.id)
        await cancel_file_tasks(old.id)
        await release_pending(db, user.id, old.id)
        old.status = "abandoned"
        # 先落库 abandoned, 再插入新 active, 避免部分唯一索引冲突
        await db.flush()
        logger.info("引导草稿已放弃: draft=%s, user=%s", old.id, user.id)

    draft = GuidedOutlineDraft(user_id=user.id, status="active", revision=0)
    db.add(draft)
    await db.flush()
    await append_message(db, draft, "ai", GUIDED_INTRO_MESSAGE)
    logger.info("引导草稿已重开: draft=%s, user=%s", draft.id, user.id)
    return draft


async def recover_stale_generation(db: AsyncSession, draft: GuidedOutlineDraft) -> bool:
    """服务重启恢复: 无在途任务但状态仍是生成中 -> 标记失败等待用户重试。

    附带终态自愈: 章节全部完成而整体状态停在非 completed(历史上修订无变动
    章节时悬空 "generating" 被本函数误标 failed)时, 直接重算为 completed,
    让确认创建按钮无需用户干预即可恢复。

    与 outline_service 的内存状态重建同一单进程假设; 只修改 ORM 对象, 不提交。
    """
    if draft.status != "active" or has_live_tasks(draft.id):
        return False
    from app.services.task_guard import any_actions_running

    if await any_actions_running(
        [
            ("guided-depth", str(draft.id)),
            ("guided-skeleton", f"{draft.id}:{draft.revision}"),
            ("guided-revision", f"{draft.id}:{draft.revision}"),
            *(
                ("guided-chapter", f"{draft.id}:{draft.revision}:{index}")
                for index in range(len(draft.chapters_json or []))
            ),
        ]
    ):
        return False
    changed = False
    if (
        draft.generation_status != "completed"
        and draft.chapters_json
        and all(ch.get("kp_status") == "completed" for ch in draft.chapters_json)
    ):
        draft.generation_status = "completed"
        changed = True
        logger.info("草稿生成状态已自愈为完成(全部章节就绪): draft=%s", draft.id)
    if draft.generation_status in ("generating", "revising"):
        chapters = copy.deepcopy(draft.chapters_json or [])
        for ch in chapters:
            if ch.get("kp_status") in ("pending", "queued", "processing"):
                ch["kp_status"] = "failed"
                ch["kp_error"] = _RECOVERY_ERROR
        if chapters:
            draft.chapters_json = chapters
        draft.generation_status = "failed"
        changed = True
        logger.info("引导草稿生成状态已恢复为失败(服务重启): draft=%s", draft.id)
    elif (
        draft.generation_status == "failed"
        and draft.chapters_json
        and any(ch.get("kp_status") in ("pending", "queued", "processing") for ch in draft.chapters_json)
    ):
        # 孤儿章节自愈: retry/修订入口的 cancel_draft_tasks 取消了在途任务, 被取消
        # 任务已把章节标成 processing 却再无机会重置(历史 bug: 逐章连点重试把先
        # 派发章永久卡在 processing, 整体状态又已落 failed, 前端 spinner 不灭且
        # 无重试按钮)。顶部 has_live_tasks 已排除在途任务, 这里的 generating 态
        # 章节必是孤儿 -> 标 failed 露出重试入口。
        chapters = copy.deepcopy(draft.chapters_json)
        for ch in chapters:
            if ch.get("kp_status") in ("pending", "queued", "processing"):
                ch["kp_status"] = "failed"
                ch["kp_error"] = _ORPHAN_ERROR
        draft.chapters_json = chapters
        changed = True
        logger.info("孤儿生成中章节已标记为失败: draft=%s", draft.id)
    if draft.depth_options_status == "generating":
        draft.depth_options_status = "failed"
        changed = True
    if changed:
        await release_pending(db, draft.user_id, draft.id)
    return changed


# ---------------------------------------------------------------------------
# 卡片动作(REST 直连; 路由负责 commit 后触发 agent 回合)
# ---------------------------------------------------------------------------


async def apply_depth_choice(db: AsyncSession, draft: GuidedOutlineDraft, depth_type: str) -> str:
    """写入深度选择并追加可见用户消息, 返回选项 label。

    depth_type 为 AI 生成的自由 slug, 合法性 = 必须在草稿的选项缓存内(非枚举成员)。

    Raises:
        ValueError: 深度选项尚未就绪或所选档位不在缓存选项中。
    """
    options = draft.depth_options_json or []
    if not options:
        msg = "深度选项尚未就绪, 请稍后再试。"
        raise ValueError(msg)
    label = next((o.get("label") for o in options if o.get("depth_type") == depth_type), None)
    if label is None:
        msg = "无效的深度选项。"
        raise ValueError(msg)
    draft.depth_type = depth_type
    await append_message(db, draft, "user", f"我选择：{label}")
    return label


async def apply_minutes_choice(db: AsyncSession, draft: GuidedOutlineDraft, daily_minutes: int) -> None:
    """写入每日时长并追加可见用户消息。"""
    await append_message(db, draft, "user", f"我选择：每天 {daily_minutes} 分钟")
    await set_draft_daily_minutes(db, draft, daily_minutes)


def _confirm_ready(draft: GuidedOutlineDraft) -> bool:
    """确认卡所需方案信息与首次题量是否齐备。"""
    return bool(
        draft.domain
        and draft.depth_type
        and draft.daily_minutes is not None
        and draft.initial_question_count is not None
        and draft.generation_status == "completed"
        and draft.chapters_json
        and 1 <= draft.initial_question_count <= initial_question_preview(draft)["maximum"]
    )


async def ensure_confirm_card_revealed(db: AsyncSession, draft_id: UUID) -> bool:
    """方案与首次题量齐备且时长选择后无 confirm 锚点时补发, 返回是否补发。

    确认卡本应由 Agent 调用 offer_final_confirm 揭示, 但模型可能只在正文里
    口头说"确认卡在下方/应该已经弹出"而漏调工具(线上连续两轮出现, 提示词
    约束不足以杜绝), 前端卡片渲染完全依赖锚点消息, 锚点缺失即卡死用户流程。
    在 minutes 选择与每轮对话结束后调用本检查: 草稿锁内揭示且幂等, Agent
    已正常揭示时不产生重复卡片。
    """
    draft = await load_draft(db, draft_id)
    if draft is None or draft.status != "active" or not _confirm_ready(draft):
        return False

    revealed = False

    async def reveal_if_missing(db_: AsyncSession, d: GuidedOutlineDraft) -> None:
        nonlocal revealed
        if not _confirm_ready(d):
            return
        messages = await load_messages(db_, draft_id)
        last_pick_seq = last_minutes_change_seq(messages)
        if not last_pick_seq:
            return
        if any((m.meta or {}).get("card") == "confirm" for m in messages if m.seq > last_pick_seq):
            return
        await append_message(
            db_,
            d,
            "ai",
            GUIDED_CONFIRM_CARD_MESSAGE.format(initial_question_count=d.initial_question_count),
            meta={"card": "confirm"},
        )
        revealed = True

    await update_draft_locked(draft_id, None, reveal_if_missing)
    if revealed:
        logger.info("确认卡已由服务端兜底补发(Agent 未调用 offer_final_confirm): draft=%s", draft_id)
    return revealed


async def apply_kp_note(
    draft_id: UUID,
    kp_id: UUID,
    note: str,
) -> str:
    """草稿锁内写知识点个性化期望(user_note)并追加可见用户消息, 返回消息文本。

    与后台生成任务/agent 工具共用同一把草稿锁 + fresh session,
    避免 chapters_json 整列回写的丢失更新竞态。

    Raises:
        KpNotFoundError: 知识点不在草稿章节中。
        DraftClosedError: 草稿已结束。
    """
    outcome: dict = {}

    async def mutate(db: AsyncSession, draft: GuidedOutlineDraft) -> None:
        chapters = copy.deepcopy(draft.chapters_json or [])
        kp = apply_kp_note_to_chapters(chapters, str(kp_id), note)
        if kp is None:
            return
        draft.chapters_json = chapters
        title = kp.get("title", "")
        text = f"写上了知识点期望：{title}" if note.strip() else f"清除了知识点期望：{title}"
        await append_message(db, draft, "user", text)
        outcome["text"] = text

    if not await update_draft_locked(draft_id, None, mutate):
        raise DraftClosedError("该草稿已结束。")
    if "text" not in outcome:
        raise KpNotFoundError("知识点不存在。")
    return outcome["text"]


async def apply_learning_mode(draft_id: UUID, learning_mode: str) -> None:
    """草稿锁内仅保存学习顺序, 不追加消息或调用 AI。

    Raises:
        DraftClosedError: 草稿已结束。
    """

    async def mutate(db: AsyncSession, draft: GuidedOutlineDraft) -> None:
        draft.learning_mode = learning_mode

    if not await update_draft_locked(draft_id, None, mutate):
        raise DraftClosedError("该草稿已结束。")


async def apply_preferences(draft_id: UUID, prefs: GuidedPreferencesRequest, *, silent: bool = False) -> None:
    """草稿锁内整体覆盖目标级学习偏好(确认卡编辑器语义)并追加可见用户消息。

    Raises:
        DraftClosedError: 草稿已结束。
    """
    summary = "、".join(prefs.style_tags) if prefs.style_tags else (prefs.style_note or "")
    text = f"更新了学习偏好：{summary}" if summary else "清空了学习偏好"

    async def mutate(db: AsyncSession, draft: GuidedOutlineDraft) -> None:
        draft.preferences_acknowledged = True
        draft.preferences_json = {
            **(draft.preferences_json or {}),
            "style_tags": prefs.style_tags,
            "style_note": prefs.style_note,
            "general_notes": prefs.general_notes,
        }
        if not silent:
            await append_message(db, draft, "user", text)

    if not await update_draft_locked(draft_id, None, mutate):
        raise DraftClosedError("该草稿已结束。")


# ---------------------------------------------------------------------------
# commit: 单事务物化到标准表
# ---------------------------------------------------------------------------


def _validate_committable(draft: GuidedOutlineDraft) -> None:
    if draft.status != "active":
        msg = "该草稿已结束。"
        raise ValueError(msg)

    if not draft.domain or not draft.depth_type or draft.daily_minutes is None:
        msg = "学习方案尚未完整, 无法创建。"
        raise ValueError(msg)
    if draft.initial_question_count is None:
        raise ValueError("请先确认首次学习题数。")
    chapters = draft.chapters_json or []
    if draft.generation_status != "completed" or not chapters:
        msg = "章节尚未生成完毕, 无法创建。"
        raise ValueError(msg)
    for ch in chapters:
        if ch.get("kp_status") != "completed" or not ch.get("knowledge_points"):
            msg = "章节尚未生成完毕, 无法创建。"
            raise ValueError(msg)
    maximum = initial_question_preview(draft)["maximum"]
    if not 1 <= draft.initial_question_count <= maximum:
        raise ValueError(f"当前大纲首次最多安排 {maximum} 题，请重新确认首次学习题数。")


@traced_resource("draft", "draft_id")
async def _commit_guided_draft(
    db: AsyncSession, draft_id: UUID, user_id: UUID, *, prepared_plan, expected_input: tuple
) -> tuple[Outline, Plan]:
    """把敲定的草稿一次性物化为 Outline + KnowledgePoint + Plan(不 commit)。

    草稿状态、知识点或计划冲突时抛出 ValueError。
    """
    result = await db.execute(
        select(GuidedOutlineDraft)
        .where(GuidedOutlineDraft.id == draft_id, GuidedOutlineDraft.user_id == user_id)
        # expire_on_commit=False 下强制以 DB 最新行覆盖 identity map 中的旧实例
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    draft = result.scalar_one_or_none()
    if draft is None:
        msg = "引导草稿不存在。"
        raise ValueError(msg)
    actual_input = (
        draft.domain,
        draft.depth_type,
        draft.chapters_json,
        draft.daily_minutes,
        draft.initial_question_count,
        draft.learning_mode,
        draft.preferences_json,
    )
    if actual_input != expected_input:
        raise ValueError("学习方案已更新，请重新确认创建")
    _validate_committable(draft)
    chapters = draft.chapters_json or []

    await cancel_draft_tasks(draft.id)
    await cancel_file_tasks(draft.id)

    # 目标级 AI 备注并入 learning_preferences(独立键 ai_notes): 备注是"用户
    # 看不见的偏好", 下游 build_preference_block 与风格偏好同块渲染, 出题/
    # 对答如流/轻松一课天然受其约束(如"内容以官方帮助文档为准")
    learning_prefs = dict(draft.preferences_json or {})
    ai_notes = normalize_ai_notes(draft.ai_notes_json)
    if ai_notes:
        learning_prefs["ai_notes"] = ai_notes

    # 附件保留对话用途；长期学习依据由明确选择并审阅的资料版本提供。
    files = list((await db.execute(select(GuidedDraftFile).where(GuidedDraftFile.draft_id == draft.id))).scalars())
    # Temporary attachments are never baked into future learning implicitly.

    outline = Outline(
        id=uuid4(),
        ai_trace_key=draft.ai_trace_key,
        user_id=user_id,
        domain=draft.domain,
        depth_type=draft.depth_type,
        chapters_json=[],
        status=OutlineStatus.active,
        is_locked=True,
        depth_options_json=draft.depth_options_json,
        learning_preferences=learning_prefs or None,
        learning_mode=draft.learning_mode or "question_first",
    )
    chapters_out: list[dict] = []
    kp_rows: list[KnowledgePoint] = []
    for ch_idx, ch in enumerate(chapters):
        children: list[str] = []
        for kp in ch.get("knowledge_points") or []:
            kp_id = UUID(str(kp["id"]))
            children.append(str(kp_id))
            kp_rows.append(
                KnowledgePoint(
                    id=kp_id,
                    outline_id=outline.id,
                    chapter_index=ch_idx,
                    title=kp.get("title", ""),
                    description=kp.get("description", ""),
                    order_index=kp.get("order_index", 0),
                    question_context=kp.get("question_context") or {},
                    user_note=kp.get("user_note"),
                    # AI 沉淀的参考链接: 落库前统一口径规范化 (scheme/去重/cap/截断)
                    reference_links=normalize_reference_links(kp.get("references")) or None,
                )
            )
        chapters_out.append(
            {"title": ch.get("title", ""), "description": ch.get("description", ""), "children": children}
        )
    outline.chapters_json = chapters_out
    db.add(outline)
    await db.flush()
    for row in kp_rows:
        db.add(row)
    await db.flush()
    from app.services.learning_materials import publish_guided

    await publish_guided(db, draft.id, outline)

    # 素材行归属转移: ready 文件挂到 Outline(draft_id 置空, 草稿清理不再波及),
    # 原件清理与所有权迁移一起提交，涵盖未就绪且即将级联删除的行。
    for f in files:
        await queue_original_deletion(db, f.storage_key, f.id)
        if f.status == "ready":
            f.draft_id = None
            f.outline_id = outline.id
        else:
            await db.delete(f)
    await db.flush()

    try:
        plan = await plan_service.generate_plan(
            db, user_id, outline.id, draft.daily_minutes, prepared_data=prepared_plan
        )
    except ValueError as e:
        raise ValueError(str(e)) from e
    plan.initial_question_count = draft.initial_question_count

    from app.services.guided_outline_common import build_bundle, load_messages

    snapshot = (await build_bundle(db, draft)).draft.model_dump(mode="json")
    for message in await load_messages(db, draft.id):
        if (message.meta or {}).get("card"):
            message.meta = {**message.meta, "draft_snapshot": snapshot, "chapters_snapshot": draft.chapters_json}
    draft.status = "committed"
    draft.committed_outline_id = outline.id
    await append_message(db, draft, "ai", GUIDED_COMMIT_SUCCESS_MESSAGE)
    logger.info(
        "引导草稿已物化为学习目标: draft=%s, outline=%s, user=%s, 章节=%d, 知识点=%d",
        draft.id,
        outline.id,
        user_id,
        len(chapters_out),
        len(kp_rows),
    )
    return outline, plan


# ---------------------------------------------------------------------------
# 清理与账号注销
# ---------------------------------------------------------------------------


async def cleanup_guided_drafts(db: AsyncSession) -> int:
    """删除过期的引导草稿(消息/素材行经 DB 级 ON DELETE CASCADE 一并删除)。返回删除行数。

    素材的原始文件对象在删行前尽力清除(避免存储孤儿对象)。
    """
    settings = get_settings()
    current = now()
    cutoffs = [
        ("abandoned", current - timedelta(days=settings.guided_draft_abandoned_retention_days)),
        ("committed", current - timedelta(days=settings.guided_draft_committed_retention_days)),
        ("active", current - timedelta(days=settings.guided_draft_idle_expire_days)),
    ]
    total = 0
    for status, cutoff in cutoffs:
        expired_ids = list(
            (
                await db.execute(
                    select(GuidedOutlineDraft.id).where(
                        GuidedOutlineDraft.status == status,
                        GuidedOutlineDraft.updated_at < cutoff,
                        ~select(Outline.id).where(Outline.id == GuidedOutlineDraft.committed_outline_id).exists(),
                    )
                )
            ).scalars()
        )
        if expired_ids:
            from app.services.learning_materials import purge_workspace_objects

            await purge_workspace_objects(db, draft_ids=expired_ids)
            await purge_files_for_drafts(db, expired_ids)
        result = await db.execute(
            delete(GuidedOutlineDraft).where(
                GuidedOutlineDraft.status == status,
                GuidedOutlineDraft.updated_at < cutoff,
                ~select(Outline.id).where(Outline.id == GuidedOutlineDraft.committed_outline_id).exists(),
            )
        )
        total += result.rowcount or 0
    await db.commit()
    return total


async def delete_guided_draft_data_by_user(db: AsyncSession, user_id: UUID) -> None:
    """删除某用户全部引导草稿及消息(账号注销兜底用, 不提交; 消息走 DB 级联)。

    素材文件: 在级联删除前登记原件清理，存储故障由后台重试。
    """
    from app.services.learning_materials import purge_workspace_objects

    await purge_workspace_objects(db, user_id=user_id)
    await purge_files_for_user(db, user_id)
    await db.execute(delete(GuidedOutlineDraft).where(GuidedOutlineDraft.user_id == user_id))


@traced_resource("draft", "draft_id")
async def commit_guided_draft(db: AsyncSession, draft_id: UUID, user_id: UUID) -> tuple[Outline, Plan]:
    from types import SimpleNamespace

    from app.services.depth_context import format_depth_context
    from app.services.guided_outline_agent import run_memo_round
    from app.services.resource_discovery import enqueue_initial

    draft = await db.scalar(
        select(GuidedOutlineDraft)
        .where(
            GuidedOutlineDraft.id == draft_id,
            GuidedOutlineDraft.user_id == user_id,
        )
        .execution_options(populate_existing=True)
    )
    if draft is None:
        raise ValueError("对话不存在")
    if draft.status == "committed" and draft.committed_outline_id:
        outline = await db.get(Outline, draft.committed_outline_id)
        plan = await plan_service.get_plan_for_outline(db, draft.committed_outline_id)
        if outline and plan:
            return outline, plan
    _validate_committable(draft)
    expected_input = copy.deepcopy(
        (
            draft.domain,
            draft.depth_type,
            draft.chapters_json,
            draft.daily_minutes,
            draft.initial_question_count,
            draft.learning_mode,
            draft.preferences_json,
        )
    )
    points, chapters = [], []
    for chapter in draft.chapters_json or []:
        children = []
        for point in chapter.get("knowledge_points", []):
            children.append(str(point["id"]))
            points.append(
                SimpleNamespace(
                    id=point["id"],
                    title=point["title"],
                    description=point.get("description", ""),
                    mastery_tag="unknown",
                )
            )
        chapters.append({"title": chapter["title"], "children": children})
    async with generation_jobs.run(
        db,
        user_id,
        "study_plan",
        f"goal-commit:{draft_id}",
        context={"draft_id": str(draft_id), "revision": draft.revision},
    ):
        await run_memo_round(draft_id, user_id)
        prepared = await plan_service._call_ai_generate_plan(
            db,
            user_id,
            draft.domain,
            format_depth_context(draft.depth_type, draft.depth_options_json),
            draft.daily_minutes,
            plan_service._build_kp_summary(points, chapters),
            0,
            0,
            len(points),
        )
        # 模型已经返回，此后才取得生成请求和草稿锁，一次提交目标、知识点、计划和结算。
        await generation_jobs.lock(db, user_id)
        outline, plan = await _commit_guided_draft(
            db, draft_id, user_id, prepared_plan=prepared, expected_input=expected_input
        )
        await enqueue_initial(db, outline)
        return outline, plan
