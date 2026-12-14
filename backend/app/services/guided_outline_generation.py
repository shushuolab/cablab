"""AI 引导式创建 — 后台生成任务(深度选项预生成 / 骨架 / 逐章知识点 / 修订)。

结构镜像 outline_service 的章节知识点异步生成:
- 任务注册表在进程内存(单进程假设, 与 _outline_kp_status 同一约定);
  服务重启后由 guided_outline_service.recover_stale_generation 把中断的
  生成标记为 failed, 用户在卡片上重试。
- 每次 DB 写入都持有草稿锁 + fresh session, 并校验 revision:
  修订/重开/换题会递增 revision, 持旧 revision 的在途写入者直接放弃,
  防止陈旧覆盖。
- 生成进度持久化在草稿行(generation_status / 每章 kp_status), 前端轮询
  bundle 即可看到进度, 不依赖内存状态。
"""

import asyncio
import copy
import logging
from collections.abc import Awaitable, Callable
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import async_session_factory
from app.models.guided_outline import GuidedOutlineDraft, GuidedOutlineMessage
from app.prompts.guided_outline_prompts import (
    GUIDED_CHAPTER_KP_FAILED_MESSAGE,
    GUIDED_CONFIRM_CARD_MESSAGE,
    GUIDED_KPS_DONE_MESSAGE,
    GUIDED_KPS_DONE_WITH_TIME_MESSAGE,
    GUIDED_OUTLINE_REVISION_SYSTEM_PROMPT,
    GUIDED_REVISION_DONE_MESSAGE,
    GUIDED_REVISION_DONE_NO_REGEN_MESSAGE,
    GUIDED_REVISION_FAILED_MESSAGE,
    GUIDED_SKELETON_FAILED_MESSAGE,
    GUIDED_SKELETON_GENERATING_MESSAGE,
)
from app.schemas.ai_response import ChapterSkeletonResponse
from app.schemas.guided_outline import GuidedDraftStatus
from app.services import outline_service
from app.services.ai_call import resolve_and_call_ai_json
from app.services.ai_tracing import traced_resource
from app.services.chapter_tasks import chapter_key, release_pending, reserve_chapters, revision_key, skeleton_key
from app.services.depth_context import format_depth_context
from app.services.generation_jobs import generation_jobs
from app.services.guided_outline_common import (
    append_message,
    draft_lock_name,
    load_draft,
    render_learner_context_block,
    set_draft_daily_minutes,
)
from app.services.kp_references import normalize_reference_links
from app.services.material_grounding import draft_context
from app.services.outline_service import _get_loop_lock
from app.services.task_guard import worker_action

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 任务注册表(进程内; 重启后 recover_stale_generation 兜底)
# ---------------------------------------------------------------------------

_guided_draft_tasks: dict[UUID, set[asyncio.Task]] = {}


def _chapter_generation_status(chapters: list[dict]) -> str:
    """批次状态在所有在途章节结束后才进入终态，单章失败不终止其他章节。"""
    states = {chapter.get("kp_status") for chapter in chapters}
    if states & {"queued", "processing"}:
        return "generating"
    if "failed" in states:
        return "failed"
    if "pending" in states:
        return "awaiting_confirmation"
    return "completed"


def _spawn(draft_id: UUID, coro: Awaitable) -> asyncio.Task:
    """创建后台任务并登记到注册表(GC 安全: done 后自动从集合移除)。"""
    task = asyncio.create_task(coro)
    _guided_draft_tasks.setdefault(draft_id, set()).add(task)
    task.add_done_callback(_guided_draft_tasks.setdefault(draft_id, set()).discard)
    return task


def has_live_tasks(draft_id: UUID) -> bool:
    """该草稿是否有在途后台任务(同步读, 单事件循环内安全)。"""
    return bool(_guided_draft_tasks.get(draft_id))


async def cancel_draft_tasks(draft_id: UUID) -> None:
    """取消并清空某草稿的全部后台任务(revise / restart / commit / retry 前调用)。"""
    async with _get_loop_lock("guided_gen"):
        tasks = _guided_draft_tasks.pop(draft_id, set())
    for task in tasks:
        task.cancel()
    if tasks:
        logger.info("已取消引导草稿后台任务: draft=%s, 数量=%d", draft_id, len(tasks))


async def update_draft_locked(
    draft_id: UUID,
    expected_revision: int | None,
    mutator: Callable[[AsyncSession, GuidedOutlineDraft], Awaitable[None]],
) -> bool:
    """草稿锁内 fresh session 载草稿, 校验 revision/status 后执行 mutator 并提交。

    返回是否实际写入(草稿非 active 或 revision 过期时返回 False)。
    """
    async with _get_loop_lock(draft_lock_name(draft_id)), async_session_factory() as db:
        owner_id = await db.scalar(select(GuidedOutlineDraft.user_id).where(GuidedOutlineDraft.id == draft_id))
        if owner_id is None:
            return False
        await generation_jobs.lock(db, owner_id)
        draft = await db.scalar(
            select(GuidedOutlineDraft)
            .where(GuidedOutlineDraft.id == draft_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if draft is None or draft.status != GuidedDraftStatus.active:
            logger.info("草稿不存在或已结束, 放弃写入: draft=%s", draft_id)
            return False
        if expected_revision is not None and draft.revision != expected_revision:
            logger.info(
                "revision 已过期, 放弃陈旧写入: draft=%s, 期望=%s, 实际=%s",
                draft_id,
                expected_revision,
                draft.revision,
            )
            return False
        await mutator(db, draft)
        await db.commit()
        return True


# ---------------------------------------------------------------------------
# 深度选项预生成(set_title 触发)
# ---------------------------------------------------------------------------


async def pregenerate_depth_options(draft_id: UUID, user_id: UUID, domain: str) -> None:
    """后台生成深度选项(3-6 档, AI 按主题自由生成)并缓存到草稿(不追加消息, 卡片由工具揭示)。"""
    _spawn(draft_id, _pregenerate_depth_options_worker(draft_id, user_id, domain))


@worker_action("guided-depth")
@traced_resource("draft", "draft_id")
async def _pregenerate_depth_options_worker(draft_id: UUID, user_id: UUID, domain: str) -> None:
    try:

        async def mark_generating(db: AsyncSession, draft: GuidedOutlineDraft) -> None:
            if draft.depth_options_status in ("none", "failed"):
                draft.depth_options_status = "generating"

        if not await update_draft_locked(draft_id, None, mark_generating):
            return
        from app.core.generation_context import included_followup

        with included_followup():
            async with async_session_factory() as db:
                draft = await load_draft(db, draft_id)
                if draft is None or draft.domain != domain:
                    return
                options = await outline_service.generate_depth_dialogue(db, user_id, domain, enable_search=True)
        serialized = outline_service.serialize_depth_options(options)

        async def save(db: AsyncSession, draft: GuidedOutlineDraft) -> None:
            if draft.domain != domain:
                # 生成期间用户换了主题, 丢弃过期结果
                logger.info("主题已变更, 丢弃过期深度选项: draft=%s", draft_id)
                return
            draft.depth_options_json = serialized
            draft.depth_options_status = "ready"

        await update_draft_locked(draft_id, None, save)
        logger.info("深度选项预生成完成: draft=%s", draft_id)
    except asyncio.CancelledError:
        return
    except Exception:
        logger.exception("深度选项预生成失败: draft=%s", draft_id)

        async def mark_failed(db: AsyncSession, draft: GuidedOutlineDraft) -> None:
            if draft.depth_options_status == "generating":
                draft.depth_options_status = "failed"

        await update_draft_locked(draft_id, None, mark_failed)


# ---------------------------------------------------------------------------
# 大纲生成(深度选定后触发): 骨架 -> 逐章知识点
# ---------------------------------------------------------------------------


async def start_outline_generation(draft_id: UUID, user_id: UUID) -> bool:
    """启动整份大纲的后台生成(取消旧任务 + revision+1 + 骨架 worker)。"""

    revision = None

    async def bump(db: AsyncSession, draft: GuidedOutlineDraft) -> None:
        nonlocal revision
        if not draft.domain or not draft.depth_type:
            logger.warning("草稿缺少主题或深度, 无法生成大纲: draft=%s", draft_id)
            return
        await release_pending(db, user_id, draft_id)
        await generation_jobs.reserve(
            db,
            user_id,
            "outline_skeleton",
            skeleton_key(draft_id, draft.revision + 1),
            context={"draft_id": str(draft_id), "revision": draft.revision + 1},
        )
        draft.revision += 1
        draft.generation_status = "generating"
        revision = draft.revision

    await update_draft_locked(draft_id, None, bump)
    if revision is None:
        return False
    await cancel_draft_tasks(draft_id)
    _spawn(draft_id, _skeleton_worker(draft_id, user_id, revision))
    logger.info("引导草稿大纲生成已启动: draft=%s, revision=%d", draft_id, revision)
    return True


@traced_resource("draft", "draft_id")
async def _skeleton_worker_inner(draft_id: UUID, user_id: UUID, revision: int) -> None:
    try:
        async with async_session_factory() as db:
            draft = await load_draft(db, draft_id)
            if draft is None or draft.status != GuidedDraftStatus.active or draft.revision != revision:
                logger.info("骨架任务已过期, 跳过: draft=%s", draft_id)
                return
            domain = draft.domain or ""
            # 所选深度档位的富化文本在派发点计算一次, 骨架与全部章节 worker 共享
            depth_context = format_depth_context(draft.depth_type, draft.depth_options_json)
            # 学习者上下文(AI 备注 + 风格偏好)与文件素材块在派发点计算一次,
            # 骨架与全部章节 worker 共享同一份; 生成中途新增的备注/约束/文件
            # 走修订路径进入下一轮
            learner_context = render_learner_context_block(draft.preferences_json, draft.ai_notes_json)
            file_context = await draft_context(db, draft_id)
            raw = await outline_service.generate_outline_skeleton(
                db,
                user_id,
                domain,
                depth_context,
                enable_search=True,
                learner_context=learner_context,
                file_context=file_context,
                material_draft_id=draft_id,
            )

        skeleton = [
            {
                "title": ch.get("title", ""),
                "description": ch.get("description", ""),
                "kp_status": "pending",
                "kp_error": None,
                "knowledge_points": [],
            }
            for ch in raw
        ]

        automatic_indices: list[int] = []

        async def persist_skeleton(db: AsyncSession, draft: GuidedOutlineDraft) -> None:
            from app.services.learning_materials import retain_material_points

            await retain_material_points(db, draft_id, skeleton, draft.chapters_json or [])
            automatic_indices.extend(i for i, chapter in enumerate(skeleton) if chapter["kp_status"] == "pending")
            # 章节落地、全部知识点预留与排队、骨架结算同事务提交，界面不出现中间确认状态。
            await reserve_chapters(db, user_id, draft_id, revision, automatic_indices)
            for index in automatic_indices:
                skeleton[index]["kp_status"] = "queued"
            draft.generation_status = _chapter_generation_status(skeleton)
            draft.chapters_json = skeleton
            await generation_jobs.finish_resource(db, user_id, skeleton_key(draft_id, revision))
            message = GUIDED_SKELETON_GENERATING_MESSAGE
            if draft.generation_status == "completed":
                message = GUIDED_KPS_DONE_MESSAGE if draft.daily_minutes is None else GUIDED_KPS_DONE_WITH_TIME_MESSAGE
            await append_message(
                db, draft, "ai", message.format(domain=domain, n=len(skeleton)), meta={"card": "outline"}
            )
            if draft.generation_status == "completed" and draft.daily_minutes is not None:
                await set_draft_daily_minutes(db, draft, draft.daily_minutes)

        if not await update_draft_locked(draft_id, revision, persist_skeleton):
            return

        snapshot = [{"title": chapter["title"], "description": chapter["description"]} for chapter in skeleton]
        for index in automatic_indices:
            _spawn(
                draft_id,
                _chapter_kp_worker(
                    draft_id, user_id, domain, depth_context, snapshot, index, revision, learner_context, file_context
                ),
            )
    except asyncio.CancelledError:
        return
    except Exception:
        logger.exception("引导草稿骨架生成失败: draft=%s", draft_id)

        async def mark_failed(db: AsyncSession, draft: GuidedOutlineDraft) -> None:
            await generation_jobs.finish_resource(
                db, user_id, skeleton_key(draft_id, revision), cancelled=True, failed=True
            )
            draft.generation_status = "failed"
            await append_message(db, draft, "ai", GUIDED_SKELETON_FAILED_MESSAGE)

        await update_draft_locked(draft_id, revision, mark_failed)


@traced_resource("draft", "draft_id")
async def _chapter_kp_worker_inner(
    draft_id: UUID,
    user_id: UUID,
    domain: str,
    depth_context: str,
    skeleton_snapshot: list[dict],
    chapter_index: int,
    revision: int,
    learner_context: str = "",
    file_context: str = "",
) -> None:
    """单章知识点生成(Agent 路径见 outline_service._run_chapter_kp_agent)。

    depth_context: 派发点计算的所选深度档位富化文本(depth_context.format_depth_context)。
    learner_context: 派发点计算的学习者上下文块; 章节 KP 生成走 Agent 路径,
    上下文含来源约束时模型会自主检索并为 KP 附带参考链接(references),
    落库前经 normalize_reference_links 统一口径(scheme/去重/cap/截断),
    空则不写键 — 与旧草稿形状及 save_kp_reference 懒创建约定逐字节兼容。
    file_context: 派发点计算的文件素材块(用户上传学习材料的消化摘要)。
    """
    claimed = False
    try:

        async def mark_processing(db: AsyncSession, draft: GuidedOutlineDraft) -> None:
            nonlocal claimed
            chapters = copy.deepcopy(draft.chapters_json or [])
            if chapter_index < len(chapters) and chapters[chapter_index].get("kp_status") == "queued":
                claimed = True
                chapters[chapter_index]["kp_status"] = "processing"
                chapters[chapter_index]["kp_error"] = None
                draft.chapters_json = chapters

        if not await update_draft_locked(draft_id, revision, mark_processing):
            return

        if not claimed:
            return
        async with async_session_factory() as db:
            kps = await outline_service.generate_chapter_kps(
                db,
                user_id,
                domain,
                depth_context,
                skeleton_snapshot,
                chapter_index,
                learner_context=learner_context,
                file_context=file_context,
                material_draft_id=draft_id,
            )

        inline = []
        for i, kp in enumerate(kps):
            item = {
                "id": str(uuid4()),
                "title": kp["title"],
                "description": kp["description"],
                "order_index": kp.get("order_index", i),
                "question_context": kp.get("question_context") or {},
                "focus": None,
                "user_note": None,
                "material_references": kp.get("material_references", []),
            }
            refs = normalize_reference_links(kp.get("references"))
            if refs:
                item["references"] = refs
            inline.append(item)

        async def persist_kps(db: AsyncSession, draft: GuidedOutlineDraft) -> None:
            chapters = copy.deepcopy(draft.chapters_json or [])
            if chapter_index >= len(chapters):
                return
            from app.services.learning_materials import bind_generated_points

            await bind_generated_points(db, draft_id, inline)
            # Accepted material proposals keep their identity across regeneration.
            retained = [p for p in chapters[chapter_index].get("knowledge_points", []) if p.get("material_accepted")]
            by_title = {p["title"].strip().casefold(): p for p in retained}
            inline_points = [by_title.pop(p["title"].strip().casefold(), p) for p in inline]
            chapters[chapter_index]["knowledge_points"] = inline_points + list(by_title.values())
            chapters[chapter_index]["kp_status"] = "completed"
            chapters[chapter_index]["kp_error"] = None
            draft.chapters_json = chapters
            await generation_jobs.finish_resource(db, user_id, chapter_key(draft_id, revision, chapter_index))
            previous_status = draft.generation_status
            draft.generation_status = _chapter_generation_status(chapters)
            if previous_status != "completed" and draft.generation_status == "completed":
                message = GUIDED_KPS_DONE_MESSAGE if draft.daily_minutes is None else GUIDED_KPS_DONE_WITH_TIME_MESSAGE
                await append_message(db, draft, "ai", message.format(n=len(chapters)))
                if draft.daily_minutes is not None:
                    # 用户可在生成前说明时长；此时才有完整题量预览，需等后续回应。
                    await set_draft_daily_minutes(db, draft, draft.daily_minutes)

        if await update_draft_locked(draft_id, revision, persist_kps):
            logger.info("引导草稿章节知识点已写入: draft=%s, chapter=%d", draft_id, chapter_index)
    except asyncio.CancelledError:
        return
    except Exception:
        logger.exception("引导草稿章节知识点生成失败: draft=%s, chapter=%d", draft_id, chapter_index)
        error_text = "本章暂未生成成功，已完成的内容已保留，请重试本章。"

        async def mark_failed(db: AsyncSession, draft: GuidedOutlineDraft) -> None:
            chapters = copy.deepcopy(draft.chapters_json or [])
            if chapter_index < len(chapters):
                chapters[chapter_index]["kp_status"] = "failed"
                chapters[chapter_index]["kp_error"] = error_text
                draft.chapters_json = chapters
            await generation_jobs.finish_resource(
                db, user_id, chapter_key(draft_id, revision, chapter_index), cancelled=True, failed=True
            )
            draft.generation_status = _chapter_generation_status(chapters)
            await append_message(db, draft, "ai", GUIDED_CHAPTER_KP_FAILED_MESSAGE.format(chapter_no=chapter_index + 1))

        await update_draft_locked(draft_id, revision, mark_failed)


# ---------------------------------------------------------------------------
# 大纲修订(revise_outline 工具触发)
# ---------------------------------------------------------------------------


def diff_chapter_skeleton(
    old_chapters: list[dict],
    new_skeleton: list[dict],
) -> tuple[list[dict], int, int]:
    """按 (title, description) 精确匹配 diff 骨架(纯函数, 单测目标)。

    匹配上的章节保留已生成的知识点(completed 才保留, 其余重置为 pending);
    新增/变更章节为 pending 空知识点; 被删除的章节丢弃。
    返回 (合并后的章节列表, 保留数, 修改/新增数)。
    """

    def key_of(ch: dict) -> tuple[str, str]:
        return ((ch.get("title") or "").strip(), (ch.get("description") or "").strip())

    old_by_key: dict[tuple[str, str], dict] = {}
    for ch in old_chapters or []:
        old_by_key.setdefault(key_of(ch), ch)

    merged: list[dict] = []
    kept = 0
    for ch in new_skeleton or []:
        old = old_by_key.get(key_of(ch))
        if old is not None and old.get("kp_status") == "completed":
            kept += 1
            merged.append(
                {
                    "title": ch.get("title", ""),
                    "description": ch.get("description", ""),
                    "kp_status": "completed",
                    "kp_error": None,
                    "knowledge_points": old.get("knowledge_points") or [],
                }
            )
        else:
            merged.append(
                {
                    "title": ch.get("title", ""),
                    "description": ch.get("description", ""),
                    "kp_status": "pending",
                    "kp_error": None,
                    "knowledge_points": [],
                }
            )
    return merged, kept, len(merged) - kept


async def start_outline_revision(draft_id: UUID, user_id: UUID, instruction: str) -> bool:
    """启动大纲整体修订(取消旧任务, generation_status -> revising)。"""

    revision_before = None

    async def mark_revising(db: AsyncSession, draft: GuidedOutlineDraft) -> None:
        nonlocal revision_before
        await release_pending(db, user_id, draft_id)
        await generation_jobs.reserve_attempt(
            db,
            user_id,
            "outline_revision",
            revision_key(draft_id, draft.revision),
            context={"draft_id": str(draft_id), "instruction": instruction},
        )
        draft.generation_status = "revising"
        revision_before = draft.revision

    await update_draft_locked(draft_id, None, mark_revising)
    if revision_before is None:
        return False
    await cancel_draft_tasks(draft_id)
    _spawn(draft_id, _revision_worker(draft_id, user_id, instruction, revision_before))
    return True


@traced_resource("draft", "draft_id")
async def _revision_worker_inner(draft_id: UUID, user_id: UUID, instruction: str, revision_before: int) -> None:
    try:
        async with async_session_factory() as db:
            draft = await load_draft(db, draft_id)
            if draft is None or draft.status != GuidedDraftStatus.active or draft.revision != revision_before:
                logger.info("修订任务已过期, 跳过: draft=%s", draft_id)
                return
            domain = draft.domain or ""
            depth_context = format_depth_context(draft.depth_type, draft.depth_options_json)
            old_chapters = copy.deepcopy(draft.chapters_json or [])
            learner_context = render_learner_context_block(draft.preferences_json, draft.ai_notes_json)
            file_context = await draft_context(db, draft_id)

        current_skeleton_text = "\n".join(
            f"{i + 1}. {ch.get('title', '')}: {ch.get('description', '')}" for i, ch in enumerate(old_chapters)
        )
        prompt = GUIDED_OUTLINE_REVISION_SYSTEM_PROMPT.format(
            domain=domain,
            depth_context=depth_context,
            current_skeleton_text=current_skeleton_text,
            instruction=instruction,
            learner_context=learner_context,
            file_context=file_context,
        )
        async with async_session_factory() as db:
            from app.services.material_grounding import draft_evidence, generate_grounded

            evidence = await draft_evidence(db, draft_id)
            if evidence:
                data, _ = await generate_grounded(
                    db,
                    user_id,
                    [],
                    "guided_outline_revision",
                    [{"role": "system", "content": prompt}],
                    schema=ChapterSkeletonResponse,
                    context=evidence,
                    temperature=0.7,
                )
            else:
                data = await resolve_and_call_ai_json(
                    db=db,
                    user_id=user_id,
                    function_point="guided_outline_revision",
                    messages=[{"role": "system", "content": prompt}],
                    schema=ChapterSkeletonResponse,
                    temperature=0.7,
                    enable_search=True,
                )

        new_skeleton = [{"title": c.title, "description": c.description} for c in data.chapters]
        merged, kept, changed = diff_chapter_skeleton(old_chapters, new_skeleton)
        new_revision = revision_before + 1

        # 修订入口已取消在途任务, 保留章若停在 processing 已成孤儿, 重新排队
        for ch in merged:
            if ch.get("kp_status") == "processing":
                ch["kp_status"] = "pending"
                ch["kp_error"] = None

        # 无变动章节(全部保留)时不会派发任何 KP worker, 必须在锁内直接落终态;
        # 否则 generation_status 悬在 "generating" 且无在途任务, 下一次轮询会被
        # recover_stale_generation 误判为"服务重启中断"而标 failed(线上已出现)
        statuses = {ch.get("kp_status") for ch in merged}
        has_pending = "pending" in statuses
        if has_pending:
            terminal_status = "awaiting_confirmation"
        elif statuses <= {"completed"}:
            terminal_status = "completed"
        else:
            terminal_status = "failed"
        done_template = GUIDED_REVISION_DONE_MESSAGE if has_pending else GUIDED_REVISION_DONE_NO_REGEN_MESSAGE

        async def persist_revision(db: AsyncSession, draft: GuidedOutlineDraft) -> None:
            from app.services.learning_materials import retain_material_points

            await retain_material_points(db, draft_id, merged, old_chapters)
            draft.chapters_json = merged
            draft.revision = new_revision
            draft.generation_status = terminal_status
            await generation_jobs.finish_resource(db, user_id, revision_key(draft_id, revision_before))
            await append_message(
                db,
                draft,
                "ai",
                done_template.format(kept=kept, changed=changed),
                meta={"card": "outline"},
            )
            # 已到确认阶段(时间线里出现过确认卡)后的修订: 把确认卡重新锚定到底部,
            # 用户无需上滑找旧卡; 旧实例由前端自动折叠为"见下方最新确认卡"存根。
            # meta 为通用 JSON 列(无 astext 比较器), 消息量小, Python 侧过滤
            metas = (
                await db.scalars(select(GuidedOutlineMessage.meta).where(GuidedOutlineMessage.draft_id == draft_id))
            ).all()
            if draft.initial_question_count is not None and any((m or {}).get("card") == "confirm" for m in metas):
                await append_message(
                    db,
                    draft,
                    "ai",
                    GUIDED_CONFIRM_CARD_MESSAGE.format(initial_question_count=draft.initial_question_count),
                    meta={"card": "confirm"},
                )

        if not await update_draft_locked(draft_id, revision_before, persist_revision):
            return

        logger.info("引导草稿大纲修订完成: draft=%s, 保留=%d, 变更=%d", draft_id, kept, changed)
    except asyncio.CancelledError:
        return
    except Exception:
        logger.exception("引导草稿大纲修订失败: draft=%s", draft_id)

        async def mark_failed(db: AsyncSession, draft: GuidedOutlineDraft) -> None:
            await generation_jobs.finish_resource(
                db, user_id, revision_key(draft_id, revision_before), cancelled=True, failed=True
            )
            draft.generation_status = "failed"
            await append_message(db, draft, "ai", GUIDED_REVISION_FAILED_MESSAGE)

        await update_draft_locked(draft_id, revision_before, mark_failed)


# ---------------------------------------------------------------------------
# 失败重试(REST retry-generation 触发)
# ---------------------------------------------------------------------------


async def retry_chapter_generation(draft_id: UUID, user_id: UUID, chapter_index: int | None = None) -> bool:
    """重试失败/中断的生成。

    无章节(骨架从未落地)时重跑整个骨架流程; 否则只重置目标章(chapter_index
    为 None 时重置全部 failed/pending/processing 章)并以当前 revision 重新派发
    (骨架未变, revision 不递增)。
    """

    spawn_info: dict = {}

    async def prepare(db: AsyncSession, draft: GuidedOutlineDraft) -> None:
        chapters = copy.deepcopy(draft.chapters_json or [])
        if not chapters:
            spawn_info["full"] = True
            return
        targets = range(len(chapters)) if chapter_index is None else [chapter_index]
        chosen = []
        for idx in targets:
            if idx < len(chapters) and chapters[idx].get("kp_status") in ("pending", "failed"):
                chosen.append(idx)
                chapters[idx]["kp_status"] = "queued"
                chapters[idx]["kp_error"] = None
        pending = chosen
        if not pending:
            # 无可重试章节(例如指定章节已完成), 不做任何变更
            spawn_info["noop"] = True
            return
        await reserve_chapters(db, user_id, draft_id, draft.revision, pending)
        draft.chapters_json = chapters
        draft.generation_status = "generating"
        spawn_info["revision"] = draft.revision
        spawn_info["domain"] = draft.domain
        spawn_info["depth_context"] = format_depth_context(draft.depth_type, draft.depth_options_json)
        spawn_info["pending"] = pending
        spawn_info["snapshot"] = [{"title": ch["title"], "description": ch.get("description", "")} for ch in chapters]
        spawn_info["learner_context"] = render_learner_context_block(draft.preferences_json, draft.ai_notes_json)
        spawn_info["file_context"] = await draft_context(db, draft_id)

    if not await update_draft_locked(draft_id, None, prepare):
        return False

    if spawn_info.get("noop"):
        return False
    if spawn_info.get("full"):
        return await start_outline_generation(draft_id, user_id)

    revision = spawn_info["revision"]
    for idx in spawn_info.get("pending", []):
        _spawn(
            draft_id,
            _chapter_kp_worker(
                draft_id,
                user_id,
                spawn_info["domain"],
                spawn_info["depth_context"],
                spawn_info["snapshot"],
                idx,
                revision,
                spawn_info.get("learner_context", ""),
                spawn_info.get("file_context", ""),
            ),
        )
    logger.info("引导草稿生成重试已派发: draft=%s, chapters=%s", draft_id, spawn_info.get("pending"))
    return True


@worker_action("guided-skeleton", lambda a: f"{a['draft_id']}:{a['revision']}")
async def _skeleton_worker(draft_id: UUID, user_id: UUID, revision: int) -> None:
    async with generation_jobs.active_resource(user_id, skeleton_key(draft_id, revision)):
        from app.services.guided_outline_agent import run_memo_round

        await run_memo_round(draft_id, user_id)
        await _skeleton_worker_inner(draft_id, user_id, revision)


@worker_action("guided-chapter", lambda a: f"{a['draft_id']}:{a['revision']}:{a['chapter_index']}")
async def _chapter_kp_worker(
    draft_id: UUID,
    user_id: UUID,
    domain: str,
    depth_context: str,
    skeleton_snapshot: list[dict],
    chapter_index: int,
    revision: int,
    learner_context: str = "",
    file_context: str = "",
) -> None:
    async with generation_jobs.active_resource(user_id, chapter_key(draft_id, revision, chapter_index)):
        await _chapter_kp_worker_inner(
            draft_id,
            user_id,
            domain,
            depth_context,
            skeleton_snapshot,
            chapter_index,
            revision,
            learner_context,
            file_context,
        )


@worker_action("guided-revision", lambda a: f"{a['draft_id']}:{a['revision_before']}")
async def _revision_worker(draft_id: UUID, user_id: UUID, instruction: str, revision_before: int) -> None:
    async with generation_jobs.active_resource(user_id, revision_key(draft_id, revision_before)):
        await _revision_worker_inner(draft_id, user_id, instruction, revision_before)
