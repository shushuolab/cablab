"""轻松一课服务层。

负责文稿 AI 生成、TTS 音频合成、文件存储，以及课堂状态查询。

渐进式音频生成:
  - Agent 逐节定稿时触发 TTS
  - TTS 结果通过 OSS AppendObject 追加到音频文件
  - 第一节音频就绪后前端即可开始收听
  - 所有节完成后写入 .done 标记并设置 status=ready
"""

import asyncio
import logging
import re
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import and_, delete, desc, func, literal, or_, select, union_all, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import local_date_of, local_now, now, today
from app.core.config import get_settings
from app.core.database import async_session_factory
from app.models.easy_lesson import EasyLesson
from app.models.knowledge_point import KnowledgePoint
from app.models.lesson_reservation import LessonReservation
from app.models.lesson_schedule import LessonSchedule, LessonScheduleRun
from app.models.outline import Outline
from app.models.user import User
from app.services import lesson_tasks
from app.services.ai_tracing import lesson_creation, traced_resource
from app.services.bailian_speech import speech_voice
from app.services.generation_jobs import generation_jobs
from app.services.jingles import insert_random_jingle
from app.services.lesson_operations import component_key, finish_audio, release_lesson
from app.services.lesson_preferences import freeze_lesson_preferences
from app.services.lesson_reservation_service import get_reservation_summaries
from app.services.lesson_tasks import finish_write
from app.services.lesson_timeline import LessonTimelineBuilder
from app.services.script_generator import (
    LessonKp,
    ScriptBeat,
    generate_lesson_script,
    generate_reserved_lesson_script,
    joined_kp_titles,
    lesson_params_from_duration,
)
from app.services.storage import get_storage_backend
from app.services.task_guard import worker_action
from app.services.tts import stream_speech
from app.utils.tts_text import TtsText

logger = logging.getLogger(__name__)
settings = get_settings()

# 语音播报语速: 约 350 字/分钟 (根据实测: 1826字 -> 315秒 -> 348字/分)
CHARS_PER_MINUTE = 350
# 目标时长
TARGET_MINUTES = 5
TARGET_WORD_COUNT = CHARS_PER_MINUTE * TARGET_MINUTES  # 1750

# 跟踪后台任务, 防止被垃圾回收
_background_tasks: set[asyncio.Task] = set()


@lesson_creation
async def start_lesson_preparation(
    db: AsyncSession,
    user: User,
    kp_ids: list[UUID],
    outline_id: UUID,
    *,
    request_id: UUID,
    duration_minutes: int = 5,
    requirements: str = "",
) -> EasyLesson:
    from app.services.lesson_reservation_service import create_reservation

    reservation = await create_reservation(
        db,
        user.id,
        request_id=request_id,
        kp_ids=kp_ids,
        outline_id=outline_id,
        scheduled_at=now(),
        duration_minutes=duration_minutes,
        requirements=requirements,
        immediate=True,
    )
    await generation_jobs.lock(db, user.id)
    await db.refresh(reservation, with_for_update=True)
    if reservation.lesson_id is not None:
        return await db.get(EasyLesson, reservation.lesson_id)
    if reservation.status != "pending":
        raise HTTPException(409, "本次制作尚未准备好，请稍后重试")
    lesson, _needs_generation = await create_reserved_lesson(db, reservation)
    reservation.lesson_id = lesson.id
    reservation.status = "generating"
    await db.commit()
    task = lesson_tasks.launch(
        lesson.id,
        _prepare_lesson(lesson.id, duration_minutes=duration_minutes, requirements=requirements),
    )
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return lesson


async def _load_lesson_kps(db: AsyncSession, lesson: EasyLesson) -> list[KnowledgePoint]:
    """加载课堂的全部知识点行 (按 effective_kp_ids 顺序, 主知识点在前)。"""
    ids = lesson.effective_kp_ids
    result = await db.execute(select(KnowledgePoint).where(KnowledgePoint.id.in_(ids)))
    rows = {kp.id: kp for kp in result.scalars().all()}
    ordered = [rows[i] for i in ids if i in rows]
    if not ordered:
        raise ValueError(f"知识点均不存在: lesson={lesson.id}, kp_ids={[str(i) for i in ids]}")
    return ordered


def _to_lesson_kps(kp_rows: list[KnowledgePoint]) -> list[LessonKp]:
    """ORM 知识点行 -> 提示词渲染用的 LessonKp 列表。"""
    return [
        LessonKp(id=kp.id, title=kp.title, description=kp.description or "", mastery=kp.mastery_tag) for kp in kp_rows
    ]


async def _update_progress(
    db: AsyncSession,
    lesson_id: UUID,
    stage: str,
    message: str,
    pct: int | None = None,
) -> None:
    """更新课堂进度信息到数据库。"""
    lesson = await db.get(EasyLesson, lesson_id)
    if lesson and lesson.status == "preparing":
        lesson.progress_stage = stage
        lesson.progress_message = message
        if pct is not None:
            lesson.progress_pct = pct
        await db.commit()


def _paragraph_beats(text: str) -> list[ScriptBeat]:
    """无演绎 beats 时的段落级拆分兜底: 按空行切段, 无演绎指令。

    单段文本返回空列表 (合成侧维持整节单次调用)。
    """
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    if len(paras) <= 1:
        return []
    return [ScriptBeat(text=p) for p in paras]


async def _tts_one_section(
    worker_db: AsyncSession,
    lesson_id: UUID,
    audio_filename: str,
    storage,
    audio_position: int,
    section_idx: int,
    text: str,
    pct: int,
    beats: list[ScriptBeat] | None = None,
    timeline: LessonTimelineBuilder | None = None,
    normalize_audio: bool = False,
) -> tuple[int, float]:
    """合成单节语音并追加到存储, 更新 DB 进度。

    Returns:
        (新的音频累计字节位置, 本节段尾静音总秒数)。

    实时与预定流水线共用此逻辑。调用方需传入独立 DB session,
    避免与主生成循环的 session 并发冲突。
    朗读音色统一读取实例配置。

    两条流水线统一使用高保真编码参数 (48kHz + 显式 160kbps CBR, 与 jingle
    资产帧参数一致 — 拼接红线, 见 tts_client 模块注释) 并过滤 markdown 标记。

    beats 非空且多段时逐段合成 (预定流水线):
      - 每段携带一句百炼 instruction，只控制朗读方式；
      - 同节共享稳定的随机种子，各段独立合成，不依赖供应商跨请求历史；
      - 每段通过 SSML 追加固定静音，形成段落停顿。
    beats 为 None (实时流水线) 时保持整节单次调用合成。

    timeline 非 None 时开启句级字幕采集, 并在音频成功落盘后把每段的
    beat 时间轴 (全局偏移的句级时间戳) 登记进构建器、随本节提交写入
    lesson.timeline_json — 字节未落盘的失败段绝不入时间轴, 两者恒一致。
    """
    await _update_progress(
        worker_db,
        lesson_id,
        f"synthesizing_section_{section_idx}",
        f"正在合成第 {section_idx} 节语音...",
        pct,
    )

    # --- 规划合成调用: (段落文本, 演绎指令) 列表 ---
    plan: list[tuple[str, str]] = []
    if beats:
        plan = [(b.text.strip(), (b.direction or "").strip()) for b in beats if b.text and b.text.strip()]
    if not plan:
        plan = [(text, "")]
    split = len(plan) > 1
    # 同节共享 seed 的来源标识，分段仍各自持有独立的百炼任务。
    section_session_id = str(uuid4()) if split else None

    audio_parts: list[bytes] = []
    # 每段的字幕句 (timeline 关闭时恒为空列表, 不进采集路径)
    beat_subtitles: list[list[dict]] = []
    for beat_idx, (beat_text, direction) in enumerate(plan, start=1):
        speech_text = TtsText(beat_text)
        chunks: list[bytes] = []
        subtitles: list[dict] | None = [] if timeline is not None else None
        async for chunk in stream_speech(
            speech_text.spoken,
            speech_voice(),
            model=settings.lesson_tts_model,
            sample_rate=settings.lesson_tts_sample_rate,
            bit_rate=settings.lesson_tts_bit_rate,
            filter_markdown=True,
            context_text=direction or None,
            section_id=section_session_id,
            tail_silence_ms=settings.lesson_beat_pause_ms if split else None,
            subtitles_out=subtitles,
        ):
            chunks.append(chunk)
        audio_bytes = b"".join(chunks)
        if normalize_audio:
            from app.utils.mp3_frames import strip_id3_tags

            audio_bytes = strip_id3_tags(audio_bytes)
        audio_parts.append(audio_bytes)
        restored_subtitles = speech_text.restore_subtitles(subtitles or [])
        if subtitles and not restored_subtitles:
            logger.warning("第 %d 节第 %d 段字幕无法对应原文，使用段落级高亮", section_idx, beat_idx)
        beat_subtitles.append(restored_subtitles)
        if split:
            logger.info(
                "第 %d 节第 %d/%d 段合成完成 (%d 字, 演绎指令: %s)",
                section_idx,
                beat_idx,
                len(plan),
                len(beat_text),
                direction or "无",
            )
    audio_bytes = b"".join(audio_parts)
    pause_seconds = settings.lesson_beat_pause_ms / 1000 * len(plan) if split else 0.0

    # AppendObject 追加到存储
    await finish_write(storage.append(audio_filename, audio_bytes, audio_position))
    audio_position += len(audio_bytes)

    # 字节已落盘, 时间轴按同序登记 (与音频流恒一致)
    if timeline is not None:
        for number, ((beat_text, _direction), part, sents) in enumerate(
            zip(plan, audio_parts, beat_subtitles, strict=True), 1
        ):
            timed = timeline.add_beat(beat_text, part, sents)
            timed.update(section_id=f"s{section_idx}", beat_id=f"s{section_idx}_b{number}")

    # 更新 DB: sections_finalized + audio_size_bytes + 部分文稿 + 时间轴
    lesson_obj = await worker_db.get(EasyLesson, lesson_id)
    if lesson_obj:
        lesson_obj.sections_finalized = section_idx
        lesson_obj.audio_size_bytes = audio_position
        # 增量更新文稿文本
        if lesson_obj.script_text:
            lesson_obj.script_text += "\n\n" + text
        else:
            lesson_obj.script_text = text
        if timeline is not None:
            lesson_obj.timeline_json = timeline.to_json()
        await worker_db.commit()

    logger.info(
        "第 %d 节音频已追加: %d bytes (%d 段), 累计 %d bytes",
        section_idx,
        len(audio_bytes),
        len(plan),
        audio_position,
    )
    return audio_position, pause_seconds


@traced_resource("lesson", "lesson_id")
async def _prepare_lesson_inner(lesson_id: UUID, duration_minutes: int = 5, requirements: str = "") -> None:
    """后台任务: AI 生成文稿 + 逐节 TTS + OSS AppendObject。

    渐进式流程:
      1. Agent 写文稿，每定稿一节就触发 section_finalized_callback
      2. callback 中: TTS 合成该节 → AppendObject 追加到 OSS → 更新 DB
      3. 所有节完成后写入 .done 标记 → status=ready
    """
    target_word_count, max_word_count, num_sections = lesson_params_from_duration(duration_minutes)
    logger.info("开始准备轻松一课: %s", lesson_id)

    worker_task: asyncio.Task | None = None
    async with async_session_factory() as db:
        try:
            # 加载课堂 + 全部知识点 + 大纲信息
            lesson = await db.get(EasyLesson, lesson_id)
            if lesson is None or lesson.status != "preparing":
                return

            await generation_jobs.require_active(db, lesson.user_id, component_key(lesson.ai_trace_key, "audio"))
            lesson_tasks.set_owner(lesson_id, lesson.user_id)

            kp_rows = await _load_lesson_kps(db, lesson)
            outline = await db.get(Outline, lesson.outline_id)
            if outline is None:
                raise ValueError(f"大纲不存在: outline={lesson.outline_id}")

            preferences = await freeze_lesson_preferences(db, lesson, requirements)

            # 提前设置 audio_filename，供前端使用
            audio_filename = f"{lesson_id}.mp3"
            lesson.audio_filename = audio_filename
            await db.commit()

            storage = get_storage_backend()

            # --- TTS 串行化队列 ---
            tts_queue: asyncio.Queue[tuple[int, str] | None] = asyncio.Queue()
            audio_position = 0  # OSS AppendObject 当前位置
            # 播放时间轴构建器 (单 worker 串行喂入, 与音频字节流同序)
            timeline = LessonTimelineBuilder(sample_rate=settings.lesson_tts_sample_rate)

            # --- 开场 jingle: 必须先于 TTS worker 写入, 保证位于 position 0 ---
            jingle_seconds = 0.0
            last_jingle: str | None = None
            audio_position, added, last_jingle = await finish_write(
                insert_random_jingle(storage, audio_filename, audio_position, exclude=last_jingle)
            )
            jingle_seconds += added
            timeline.add_gap(added)

            async def tts_worker() -> None:
                """TTS worker: 从队列中取出节文本，合成音频并追加到 OSS。

                使用独立的 DB session，避免与主 agent 循环的 session 并发冲突。
                第 2 节起在正文音频之前插入节间 jingle (随机选曲, 避开上一段)。
                """
                nonlocal audio_position, jingle_seconds, last_jingle
                async with async_session_factory() as worker_db:
                    while True:
                        item = await tts_queue.get()
                        if item is None:  # sentinel, stop worker
                            tts_queue.task_done()
                            break
                        section_idx, text = item
                        try:
                            if section_idx >= 2:
                                audio_position, added, last_jingle = await finish_write(
                                    insert_random_jingle(storage, audio_filename, audio_position, exclude=last_jingle)
                                )
                                jingle_seconds += added
                                timeline.add_gap(added)
                            pct = 67 + min(int(section_idx / num_sections * 20), 20)
                            audio_position, _ = await _tts_one_section(
                                worker_db,
                                lesson_id,
                                audio_filename,
                                storage,
                                audio_position,
                                section_idx,
                                text,
                                pct,
                                timeline=timeline,
                            )
                        except Exception:
                            logger.exception("第 %d 节 TTS 失败，跳过", section_idx)
                            await worker_db.rollback()
                        finally:
                            tts_queue.task_done()

            # 启动 TTS worker
            worker_task = asyncio.create_task(tts_worker())

            # --- 定义回调 ---

            async def section_finalized_callback(section_idx: int, text: str) -> None:
                """节定稿回调: 入队给 TTS worker。"""
                await tts_queue.put((section_idx, text))

            async def progress_callback(stage: str, message: str, pct: int) -> None:
                await _update_progress(db, lesson_id, stage, message, pct)

            # ---- 第一步: AI 生成文稿 (Agent 流水线，内部逐节触发 TTS) ----
            logger.info(
                "开始 AI 文稿生成, kp=%s, 目标=%d 字", joined_kp_titles(_to_lesson_kps(kp_rows)), target_word_count
            )

            from app.services.material_grounding import load_context

            evidence = await load_context(db, lesson.user_id, [kp.id for kp in kp_rows])
            if evidence:
                evidence.prompt()
                lesson.evidence_snapshot = evidence.snapshot()
                await db.commit()
            final_script, total_sections = await generate_lesson_script(
                db=db,
                user_id=lesson.user_id,
                domain=outline.domain,
                kps=_to_lesson_kps(kp_rows),
                requirements=requirements,
                evidence_snapshot=lesson.evidence_snapshot,
                preference_snapshot=preferences,
                target_word_count=target_word_count,
                max_word_count=max_word_count,
                num_sections=num_sections,
                progress_callback=progress_callback,
                section_finalized_callback=section_finalized_callback,
            )
            word_count = len(final_script)
            logger.info("文稿生成完成, 字数=%d, 总节数=%d", word_count, total_sections)

            # 更新 total_sections
            lesson_obj = await db.get(EasyLesson, lesson_id)
            if lesson_obj:
                lesson_obj.total_sections = total_sections
                await db.commit()

            # ---- 第二步: 等待所有 TTS 完成 ----
            await tts_queue.join()  # 等待队列中所有任务完成
            await tts_queue.put(None)  # 发送停止信号
            await worker_task  # 等待 worker 退出

            # --- 结尾 jingle: 正文全部落盘后、.done 标记之前 ---
            audio_position, added, last_jingle = await finish_write(
                insert_random_jingle(storage, audio_filename, audio_position, exclude=last_jingle)
            )
            jingle_seconds += added
            timeline.add_gap(added)

            logger.info("所有 TTS 任务完成, 音频累计 %d bytes", audio_position)

            # ---- 第三步: 写入 .done 标记 ----
            await _update_progress(db, lesson_id, "completing", "即将完成...", 95)
            await finish_write(storage.put_empty(f"{audio_filename}.done"))
            logger.info(".done 标记已写入")

            # ---- 第四步: 最终状态更新 ----
            await generation_jobs.lock(db, lesson.user_id)
            completed = await db.execute(
                update(EasyLesson)
                .where(EasyLesson.id == lesson_id, EasyLesson.status == "preparing")
                .values(
                    script_text=final_script,
                    word_count=word_count,
                    duration_seconds=int(word_count / CHARS_PER_MINUTE * 60 + jingle_seconds),
                    audio_size_bytes=audio_position,
                    status="ready",
                    audio_completed_at=now(),
                    progress_stage=None,
                    progress_message=None,
                    progress_pct=None,
                )
            )
            if completed.rowcount:
                await finish_audio(db, lesson.user_id, lesson.ai_trace_key)
                await db.execute(
                    update(LessonReservation)
                    .where(
                        LessonReservation.lesson_id == lesson_id,
                        LessonReservation.presentation_mode == "audio",
                        LessonReservation.status == "generating",
                    )
                    .values(status="ready", fail_reason=None)
                )
            await db.commit()
            if not completed.rowcount:
                return

            # 临时保存文稿到本地，方便检查
            scripts_dir = Path(settings.storage_local_path) / "scripts"
            scripts_dir.mkdir(parents=True, exist_ok=True)
            ts = local_now().strftime("%Y%m%d_%H%M%S")
            script_path = scripts_dir / f"{ts}_{lesson_id}.txt"
            script_path.write_text(final_script, encoding="utf-8")
            logger.info("文稿已临时保存: %s", script_path)

            logger.info(
                "轻松一课准备完成: id=%s, 字数=%d, 预估时长=%ds, 音频=%d bytes",
                lesson_id,
                word_count,
                int(word_count / CHARS_PER_MINUTE * 60 + jingle_seconds),
                audio_position,
            )

        except Exception:
            logger.exception("轻松一课准备失败: %s", lesson_id)
            # 回滚并标记失败
            await db.rollback()
            owner_id = await db.scalar(select(EasyLesson.user_id).where(EasyLesson.id == lesson_id))
            if owner_id:
                await generation_jobs.lock(db, owner_id)
            lesson = await db.get(EasyLesson, lesson_id, populate_existing=True)
            if lesson and lesson.status == "preparing":
                await release_lesson(db, lesson.user_id, lesson.ai_trace_key, failed=True)
                lesson.status = "failed"
                lesson.progress_stage = None
                lesson.progress_message = None
                lesson.progress_pct = None
                await db.commit()

        finally:
            if worker_task is not None:
                if not worker_task.done():
                    worker_task.cancel()
                await asyncio.gather(worker_task, return_exceptions=True)


async def get_lesson_status(db: AsyncSession, user: User) -> dict:
    """查询当前用户的轻松一课状态，包含进度信息。"""
    user_id = user.id
    today_date = today()

    # 查询正在准备的课堂（含预定课堂，用于任务状态展示）
    result = await db.execute(
        select(EasyLesson).where(
            and_(
                EasyLesson.user_id == user_id,
                EasyLesson.status.in_(("preparing", "stopping")),
                EasyLesson.lesson_date == today_date,
            )
        )
    )
    preparing_all = result.scalars().all()

    # 预定课堂走高质量生成流水线 (不支持提前收听), 其准备中的课堂
    # 不进入"准备中"进度卡片, 只在预定列表中展示状态
    reserved_lesson_ids: set[UUID] = set()
    if preparing_all:
        result = await db.execute(
            select(LessonReservation.lesson_id).where(
                LessonReservation.lesson_id.in_([lesson.id for lesson in preparing_all]),
                LessonReservation.status == "generating",
            )
        )
        reserved_lesson_ids = set(result.scalars().all())
    preparing = [lesson for lesson in preparing_all if lesson.id not in reserved_lesson_ids]

    # 查询今日已就绪的课堂 (含全部知识点标题)，按完成时间倒序
    result = await db.execute(
        select(EasyLesson)
        .where(
            and_(
                EasyLesson.user_id == user_id,
                EasyLesson.status == "ready",
                or_(
                    EasyLesson.presentation_mode == "audio",
                    EasyLesson.visual_status.in_(("ready", "failed", "cancelled")),
                ),
                EasyLesson.outline_id.is_not(None),
                EasyLesson.lesson_date == today_date,
            )
        )
        .order_by(EasyLesson.created_at.desc())
    )
    ready_lessons = list(result.scalars().all())

    # 就绪课堂涉及的全部知识点标题 (一次 IN 查询)
    ready_title_map: dict[UUID, str] = {}
    all_ready_kp_ids = {kid for les in ready_lessons for kid in les.effective_kp_ids}
    if all_ready_kp_ids:
        title_rows = await db.execute(
            select(KnowledgePoint.id, KnowledgePoint.title).where(KnowledgePoint.id.in_(all_ready_kp_ids))
        )
        ready_title_map = {row.id: row.title for row in title_rows.all()}

    status = "idle"
    preparing_lesson_id = None
    preparing_kp_ids: list[str] = []
    preparing_progress: int | None = None
    preparing_stage: str | None = None
    preparing_message: str | None = None
    preparing_sections_finalized = 0
    preparing_total_sections: int | None = None
    preparing_audio_size = 0

    if preparing:
        status = "preparing"
        p = preparing[0]
        preparing_lesson_id = str(p.id)
        preparing_stage = "stopping" if p.status == "stopping" else p.progress_stage
        preparing_message = "正在停止备课…" if p.status == "stopping" else p.progress_message
        preparing_progress = p.progress_pct or 0
        preparing_sections_finalized = p.sections_finalized
        preparing_total_sections = p.total_sections
        preparing_audio_size = p.audio_size_bytes
    elif ready_lessons:
        status = "ready"

    # 选择器禁用需覆盖所有准备中的知识点 (含预定课堂; 多知识点课堂展平为全部 KP,
    # 与服务层 ANY-OVERLAP 去重语义一致)
    if preparing_all:
        preparing_kp_ids = [str(kid) for les in preparing_all for kid in les.effective_kp_ids]

    # 预定摘要 (活跃 + 近期已结)
    reservations = await get_reservation_summaries(db, user_id)

    return {
        "status": status,
        "preparing_lesson_id": preparing_lesson_id,
        "preparing_kp_ids": preparing_kp_ids,
        "preparing_progress": preparing_progress,
        "preparing_stage": preparing_stage,
        "preparing_message": preparing_message,
        "preparing_sections_finalized": preparing_sections_finalized,
        "preparing_total_sections": preparing_total_sections,
        "preparing_audio_size": preparing_audio_size,
        "today_ready_kp_ids": [str(kid) for les in ready_lessons for kid in les.effective_kp_ids],
        "today_ready_lessons": [
            {
                "kp_id": str(les.kp_id),
                "lesson_id": str(les.id),
                "kp_title": ready_title_map.get(les.kp_id, "未知知识点"),
                "kp_ids": [str(kid) for kid in les.effective_kp_ids],
                "kp_titles": [t for t in (ready_title_map.get(kid, "") for kid in les.effective_kp_ids) if t],
                "listened": les.listened_at is not None,
            }
            for les in ready_lessons
        ],
        "reservations": reservations,
    }


async def list_listened_lessons(
    db: AsyncSession,
    user_id: UUID,
    *,
    offset: int = 0,
    limit: int = 20,
    library: bool = False,
    include_failed: bool = False,
) -> dict:
    """分页查询用户已听完的课堂 (status=ready 且 listened_at 非空, 最新在前)。

    口径与 lesson_learner_context.get_listened_lessons_text / content_summary
    的"已听完"过滤一致; listened_at 由 /complete 首次调用写入, 即首次听完时间。
    """
    if library:
        return await list_library_lessons(db, user_id, offset=offset, limit=limit, include_failed=include_failed)
    base_where = and_(
        EasyLesson.user_id == user_id,
        EasyLesson.status == "ready",
        EasyLesson.listened_at.is_not(None),
    )

    total_result = await db.execute(select(func.count(EasyLesson.id)).where(base_where))
    total = total_result.scalar() or 0

    result = await db.execute(
        select(EasyLesson)
        .where(base_where)
        # created_at 作 tie-break, 保证同一时刻听完的多条记录分页稳定
        .order_by(
            desc(EasyLesson.listened_at),
            desc(EasyLesson.created_at),
            desc(EasyLesson.id),
        )
        .offset(offset)
        .limit(limit)
    )
    lessons = list(result.scalars().all())

    # 批量取全部知识点标题 (一次 IN 查询, 镜像 get_lesson_status)
    title_map: dict[UUID, str] = {}
    all_kp_ids = {kid for les in lessons for kid in les.effective_kp_ids}
    if all_kp_ids:
        title_rows = await db.execute(
            select(KnowledgePoint.id, KnowledgePoint.title).where(KnowledgePoint.id.in_(all_kp_ids))
        )
        title_map = {row.id: row.title for row in title_rows.all()}

    return {
        "items": [
            {
                "lesson_id": str(les.id),
                "kp_id": str(les.source_kp_id),
                "kp_title": title_map.get(les.source_kp_id)
                or les.archived_kp_titles.get(les.source_kp_id, "未知知识点"),
                "kp_ids": [str(kid) for kid in les.effective_kp_ids],
                "kp_titles": [
                    t
                    for t in (
                        (title_map.get(kid) or les.archived_kp_titles.get(kid, "")) for kid in les.effective_kp_ids
                    )
                    if t
                ],
                "duration_seconds": les.duration_seconds,
                "listened_at": les.listened_at,
                "audio_completed_at": les.audio_completed_at,
                "playback_started_at": les.playback_started_at,
                "lesson_date": les.lesson_date.isoformat(),
            }
            for les in lessons
        ],
        "total": total,
        "offset": offset,
        "limit": limit,
    }


async def list_library_lessons(
    db: AsyncSession, user_id: UUID, *, offset: int = 0, limit: int = 20, include_failed: bool = True
) -> dict:
    """完整课堂及生成失败记录。合并未创建课堂的失败预约，分页前去重。"""
    included_lesson = and_(EasyLesson.status == "ready", EasyLesson.audio_completed_at.is_not(None))
    if include_failed:
        included_lesson = or_(included_lesson, EasyLesson.status == "failed")
    lesson_entries = select(
        EasyLesson.id,
        literal("lesson").label("source"),
        func.coalesce(EasyLesson.audio_completed_at, EasyLesson.created_at).label("occurred_at"),
        EasyLesson.created_at,
    ).where(EasyLesson.user_id == user_id, included_lesson)
    linked_lesson_in_library = (
        select(EasyLesson.id)
        .where(
            EasyLesson.id == LessonReservation.lesson_id,
            EasyLesson.user_id == user_id,
            included_lesson,
        )
        .exists()
    )
    reservation_entries = select(
        LessonReservation.id,
        literal("reservation").label("source"),
        LessonReservation.created_at.label("occurred_at"),
        LessonReservation.created_at,
    ).where(
        LessonReservation.user_id == user_id,
        LessonReservation.status == "failed",
        ~linked_lesson_in_library,
    )
    # Older clients only understand playable lessons; new clients opt into failed entries.
    entries = (union_all(lesson_entries, reservation_entries) if include_failed else lesson_entries).subquery()
    total = (await db.execute(select(func.count()).select_from(entries))).scalar_one()
    page = (
        await db.execute(
            select(entries)
            .order_by(entries.c.occurred_at.desc(), entries.c.created_at.desc(), entries.c.id.desc(), entries.c.source)
            .offset(offset)
            .limit(limit)
        )
    ).all()
    lesson_ids = [entry.id for entry in page if entry.source == "lesson"]
    reservation_ids = [entry.id for entry in page if entry.source == "reservation"]
    lessons = (await db.execute(select(EasyLesson).where(EasyLesson.id.in_(lesson_ids)))).scalars().all()
    reservations = (
        (await db.execute(select(LessonReservation).where(LessonReservation.id.in_(reservation_ids)))).scalars().all()
    )
    rows = {("lesson", row.id): row for row in lessons}
    rows.update({("reservation", row.id): row for row in reservations})
    all_kp_ids = {kid for row in [*lessons, *reservations] for kid in row.effective_kp_ids}
    title_map = dict(
        (await db.execute(select(KnowledgePoint.id, KnowledgePoint.title).where(KnowledgePoint.id.in_(all_kp_ids))))
        .tuples()
        .all()
    )
    items = []
    for entry in page:
        row = rows[(entry.source, entry.id)]
        is_lesson = isinstance(row, EasyLesson)
        primary_id = row.source_kp_id if is_lesson else row.kp_id
        archived = row.archived_kp_titles if is_lesson else {}
        items.append(
            {
                "id": f"{entry.source}:{row.id}",
                "lesson_id": str(row.id) if is_lesson else None,
                "presentation_mode": row.presentation_mode,
                "visual_status": row.visual_status if is_lesson else "not_requested",
                "status": row.status,
                "kp_id": str(primary_id),
                "kp_title": title_map.get(primary_id) or archived.get(primary_id, "未知知识点"),
                "kp_ids": [str(kid) for kid in row.effective_kp_ids],
                "kp_titles": [
                    title for kid in row.effective_kp_ids if (title := title_map.get(kid) or archived.get(kid, ""))
                ],
                "duration_seconds": row.duration_seconds if is_lesson else None,
                "listened_at": row.listened_at if is_lesson and row.status == "ready" else None,
                "audio_completed_at": row.audio_completed_at if is_lesson else None,
                "playback_started_at": row.playback_started_at if is_lesson else None,
                "created_at": row.created_at,
                "lesson_date": (row.lesson_date if is_lesson else local_date_of(row.scheduled_at)).isoformat(),
            }
        )
    return {"items": items, "total": total, "offset": offset, "limit": limit}


async def get_lesson_detail(db: AsyncSession, user_id: UUID, lesson_id: UUID) -> EasyLesson | None:
    """获取课堂详情, 验证用户归属。"""
    lesson = await db.get(EasyLesson, lesson_id)
    if lesson is None or lesson.user_id != user_id:
        return None
    return lesson


async def get_today_lesson_for_kp(db: AsyncSession, user_id: UUID, kp_id: UUID) -> EasyLesson | None:
    """获取今日该知识点已就绪的课堂。"""
    today_date = today()
    result = await db.execute(
        select(EasyLesson).where(
            and_(
                EasyLesson.user_id == user_id,
                EasyLesson.kp_id == kp_id,
                EasyLesson.status == "ready",
                EasyLesson.lesson_date == today_date,
            )
        )
    )
    return result.scalar_one_or_none()


# ---------------------------------------------------------------------------
# 预定生成流水线
# ---------------------------------------------------------------------------


async def create_reserved_lesson(db: AsyncSession, reservation: LessonReservation) -> tuple[EasyLesson, bool]:
    """同一制作意图只创建一份课堂；创建前确认音频部分已有有效预留。

    Returns:
        (lesson, needs_generation): 已关联课堂时返回原记录，避免重复制作。
    """
    lesson_date = local_date_of(reservation.scheduled_at)

    if reservation.lesson_id is not None:
        existing = await db.get(EasyLesson, reservation.lesson_id)
        if existing is not None:
            return existing, False
    await generation_jobs.require_active(db, reservation.user_id, component_key(reservation.ai_trace_key, "audio"))

    # 显式指定 lesson_date (收听时间对应日期), 区别于实际生成日期
    lesson = EasyLesson(
        ai_trace_key=reservation.ai_trace_key,
        user_id=reservation.user_id,
        kp_id=reservation.kp_id,
        kp_ids=[str(k) for k in reservation.effective_kp_ids],
        outline_id=reservation.outline_id,
        presentation_mode=reservation.presentation_mode,
        visual_status="queued" if reservation.presentation_mode == "illustrated" else "not_requested",
        visual_draft=(
            {"director_protocol": get_settings().lesson_visual_director_protocol}
            if reservation.presentation_mode == "illustrated"
            else None
        ),
        status="preparing",
        lesson_date=lesson_date,
    )
    db.add(lesson)
    await db.flush()
    await db.refresh(lesson)

    logger.info("创建预定课堂: id=%s, reservation=%s, kp=%s", lesson.id, reservation.id, reservation.kp_id)
    return lesson, True


@traced_resource("lesson", "lesson_id")
async def _prepare_reserved_lesson_inner(lesson_id: UUID, reservation_id: UUID) -> None:
    """后台任务: 预定课堂非渐进式流水线。

    流程 (全部完成后才合成语音, 不做边写边播):
      1. Agent 生成全文分节文稿 (联网搜索 + thinking + 工具全开,
         审核要求融入写作循环, 定稿前 Agent 自查)
      2. 逐节 TTS + AppendObject 追加
      3. 写入 .done 标记 -> status=ready
    """
    logger.info("开始准备预定轻松一课: lesson=%s, reservation=%s", lesson_id, reservation_id)

    async with async_session_factory() as db:
        try:
            lesson = await db.get(EasyLesson, lesson_id)
            if lesson is None or lesson.status != "preparing":
                logger.error("预定轻松一课不存在: %s", lesson_id)
                return
            await generation_jobs.require_active(db, lesson.user_id, component_key(lesson.ai_trace_key, "audio"))
            lesson_tasks.set_owner(lesson_id, lesson.user_id)
            reservation = await db.get(LessonReservation, reservation_id)
            if reservation is None or reservation.status not in ("generating", "pending"):
                logger.error("预定记录已结束或不存在: %s", reservation_id)
                return

            kp_rows = await _load_lesson_kps(db, lesson)
            outline = await db.get(Outline, lesson.outline_id)
            if outline is None:
                raise ValueError(f"大纲不存在: outline={lesson.outline_id}")

            preferences = await freeze_lesson_preferences(db, lesson, reservation.requirements or "")

            audio_filename = f"{lesson_id}.mp3"
            lesson.audio_filename = audio_filename
            await db.commit()

            storage = get_storage_backend()

            async def progress_callback(stage: str, message: str, pct: int) -> None:
                await _update_progress(db, lesson_id, stage, message, pct)

            # 时长 -> 字数/节数
            target_word_count, max_word_count, num_sections = lesson_params_from_duration(reservation.duration_minutes)

            voice_type = speech_voice()
            logger.info("预定课堂朗读音色: %s", voice_type)

            # ---- 第一步: Agent 生成全文分节文稿 ----
            logger.info(
                "开始预定文稿生成: kp=%s, 时长=%d 分钟, 目标=%d 字, 节数=%d",
                joined_kp_titles(_to_lesson_kps(kp_rows)),
                reservation.duration_minutes,
                target_word_count,
                num_sections,
            )
            saved_tts = dict(lesson.tts_metadata or {})
            resume_tts = bool(lesson.script_json and saved_tts.get("script_revision") == lesson.script_json["revision"])
            if resume_tts:
                from app.services.script_generator import LessonSection

                sections = [
                    LessonSection(text=s["text"], beats=[ScriptBeat(text=b["text"]) for b in s["beats"]])
                    for s in lesson.script_json["sections"]
                ]
            else:
                from app.services.material_grounding import load_context

                source_lesson = await db.get(EasyLesson, lesson_id)
                evidence = await load_context(db, source_lesson.user_id, [kp.id for kp in kp_rows])
                if evidence:
                    evidence.prompt()
                    source_lesson.evidence_snapshot = evidence.snapshot()
                    await db.commit()
                sections = await generate_reserved_lesson_script(
                    evidence_snapshot=source_lesson.evidence_snapshot,
                    db=db,
                    user_id=lesson.user_id,
                    domain=outline.domain,
                    kps=_to_lesson_kps(kp_rows),
                    requirements=reservation.requirements or "",
                    preference_snapshot=preferences,
                    target_word_count=target_word_count,
                    num_sections=num_sections,
                    max_word_count=max_word_count,
                    progress_callback=progress_callback,
                )
            from app.services.lesson_visual_timing import freeze_script

            total_sections = len(sections)
            lesson_obj = await db.get(EasyLesson, lesson_id)
            if lesson_obj:
                lesson_obj.total_sections = total_sections
                lesson_obj.script_json = freeze_script(sections)
                if not resume_tts:
                    lesson_obj.tts_metadata = {
                        "script_revision": lesson_obj.script_json["revision"],
                        "status": "dispatching",
                    }
                await db.commit()

            # 组装全文 (审核要求已融入写作循环, 无独立审核调用);
            # 展示文稿只含正文, 演绎指令 (beats.direction) 仅供合成消费, 不落库
            final_script = "\n\n".join(sec.text for sec in sections)
            word_count = len(final_script)
            beats_total = sum(len(sec.beats) for sec in sections)
            logger.info("预定文稿完成, 字数=%d, 总节数=%d, 演绎段=%d", word_count, total_sections, beats_total)

            tts_metadata = {
                "provider": "bailian",
                "model": settings.lesson_tts_model,
                "voice": voice_type,
                "sample_rate": settings.lesson_tts_sample_rate,
                "bit_rate": settings.lesson_tts_bit_rate,
                "script_revision": lesson_obj.script_json["revision"],
                "status": "selected",
            }
            lesson_obj.tts_metadata = tts_metadata
            if resume_tts:
                # A crashed append must never leave an old tail or duplicate a section on recovery.
                await finish_write(storage.delete(audio_filename))
                await finish_write(storage.delete(f"{audio_filename}.done"))
                lesson_obj.script_text = None
                lesson_obj.timeline_json = None
                lesson_obj.sections_finalized = 0
                lesson_obj.audio_size_bytes = 0
            await db.commit()

            # ---- 第二步: 开场 jingle + 逐节 TTS (第 2 节起前插节间 jingle) + 结尾 jingle ----
            audio_position = 0
            jingle_seconds = 0.0
            pause_seconds_total = 0.0
            last_jingle: str | None = None
            # 播放时间轴构建器 (串行循环内喂入, 与音频字节流同序)
            timeline = LessonTimelineBuilder(sample_rate=settings.lesson_tts_sample_rate)
            audio_position, added, last_jingle = await finish_write(
                insert_random_jingle(storage, audio_filename, audio_position, exclude=last_jingle)
            )
            jingle_seconds += added
            timeline.add_gap(added)
            async with async_session_factory() as worker_db:
                for idx, sec in enumerate(sections, start=1):
                    if idx >= 2:
                        audio_position, added, last_jingle = await finish_write(
                            insert_random_jingle(storage, audio_filename, audio_position, exclude=last_jingle)
                        )
                        jingle_seconds += added
                        timeline.add_gap(added)
                    pct = 70 + min(int(idx / max(total_sections, 1) * 20), 20)
                    # writer 未产出 beats 的节按空行段落拆分兜底 (无演绎指令, 仍有段落停顿)
                    beats = sec.beats or _paragraph_beats(sec.text)
                    audio_position, pauses = await _tts_one_section(
                        worker_db,
                        lesson_id,
                        audio_filename,
                        storage,
                        audio_position,
                        idx,
                        sec.text,
                        pct,
                        beats=beats,
                        timeline=timeline,
                        normalize_audio=True,
                    )
                    pause_seconds_total += pauses
            audio_position, added, last_jingle = await finish_write(
                insert_random_jingle(storage, audio_filename, audio_position, exclude=last_jingle)
            )
            jingle_seconds += added
            timeline.add_gap(added)
            logger.info("所有 TTS 任务完成, 音频累计 %d bytes, 段间停顿 %.1fs", audio_position, pause_seconds_total)

            # ---- 第三步: 写入 .done 标记 + 最终状态 ----
            await _update_progress(db, lesson_id, "completing", "即将完成...", 95)
            await finish_write(storage.put_empty(f"{audio_filename}.done"))
            logger.info(".done 标记已写入")

            await generation_jobs.lock(db, lesson.user_id)
            completed = await db.execute(
                update(EasyLesson)
                .where(EasyLesson.id == lesson_id, EasyLesson.status == "preparing")
                .values(
                    script_text=final_script,
                    word_count=word_count,
                    duration_seconds=int(word_count / CHARS_PER_MINUTE * 60 + jingle_seconds + pause_seconds_total),
                    audio_size_bytes=audio_position,
                    status="ready",
                    audio_completed_at=now(),
                    tts_metadata={**tts_metadata, "status": "succeeded"},
                    progress_stage=None,
                    progress_message=None,
                    progress_pct=None,
                )
            )
            if completed.rowcount:
                await finish_audio(db, lesson.user_id, lesson.ai_trace_key)
                await db.execute(
                    update(LessonReservation)
                    .where(
                        LessonReservation.lesson_id == lesson_id,
                        LessonReservation.presentation_mode == "audio",
                        LessonReservation.status == "generating",
                    )
                    .values(status="ready", fail_reason=None)
                )
            await db.commit()
            if not completed.rowcount:
                return

            # 同事务内把预定收敛为就绪, 立即释放同一用户并发位;
            # 否则要等调度器传播 (最长一个轮询周期), 期间课堂会同时
            # 出现在预定列表 ("准备中") 与"今日可收听"两处
            reservation = await db.get(LessonReservation, reservation_id)
            if reservation and reservation.status == "generating" and reservation.presentation_mode == "audio":
                reservation.status = "ready"
                reservation.fail_reason = None
                await db.commit()

            if lesson_obj and lesson_obj.presentation_mode == "illustrated":
                from app.services.lesson_visual import launch_visual_job

                launch_visual_job(lesson_id)

            logger.info(
                "预定轻松一课准备完成: id=%s, 字数=%d, 预估时长=%ds, 音频=%d bytes",
                lesson_id,
                word_count,
                int(word_count / CHARS_PER_MINUTE * 60 + jingle_seconds + pause_seconds_total),
                audio_position,
            )

        except Exception:
            logger.exception("预定轻松一课准备失败: %s", lesson_id)
            await db.rollback()
            owner_id = await db.scalar(select(EasyLesson.user_id).where(EasyLesson.id == lesson_id))
            if owner_id:
                await generation_jobs.lock(db, owner_id)
            lesson = await db.get(EasyLesson, lesson_id, populate_existing=True)
            if lesson and lesson.status == "preparing":
                await release_lesson(db, lesson.user_id, lesson.ai_trace_key, failed=True)
                lesson.status = "failed"
                lesson.progress_stage = None
                lesson.progress_message = None
                lesson.progress_pct = None
                await db.commit()


_stop_tasks: dict[tuple[UUID, UUID], asyncio.Task] = {}


def _start_stop(user_id: UUID, lesson_id: UUID, reservation_id: UUID | None = None) -> asyncio.Task:
    key = (user_id, lesson_id)
    if key not in _stop_tasks or _stop_tasks[key].done():
        task = asyncio.create_task(_stop_lesson(user_id, lesson_id, reservation_id))
        _stop_tasks[key] = task

        def finished(done: asyncio.Task) -> None:
            if _stop_tasks.get(key) is done:
                _stop_tasks.pop(key, None)
            if not done.cancelled() and (error := done.exception()):
                logger.error("停止课堂未完成，保留记录供重试: %s: %s", lesson_id, error)

        task.add_done_callback(finished)
    return _stop_tasks[key]


async def stop_lesson_preparation(user_id: UUID, lesson_id: UUID, reservation_id: UUID | None = None) -> dict:
    # The operation owns its session and survives a disconnected client.
    return await asyncio.shield(_start_stop(user_id, lesson_id, reservation_id))


async def resume_stopping_lessons() -> None:
    async with async_session_factory() as db:
        rows = (
            await db.execute(select(EasyLesson.user_id, EasyLesson.id).where(EasyLesson.status == "stopping"))
        ).all()
    for user_id, lesson_id in rows:
        _start_stop(user_id, lesson_id)


async def _stop_lesson(user_id: UUID, lesson_id: UUID, reservation_id: UUID | None = None) -> dict:
    requested_id = lesson_id
    async with async_session_factory() as db:
        await generation_jobs.lock(db, user_id)
        lesson = await db.get(EasyLesson, lesson_id)
        if lesson is not None and lesson.user_id != user_id:
            raise HTTPException(404, "课堂不存在")
        linked = []
        if reservation_id is not None:
            reservation = (
                await db.execute(
                    select(LessonReservation).where(LessonReservation.id == reservation_id).with_for_update()
                )
            ).scalar_one_or_none()
            if reservation is not None:
                if reservation.user_id != user_id:
                    raise HTTPException(404, "预约不存在")
                linked.append(reservation)
                if reservation.lesson_id is not None:
                    lesson = await db.get(EasyLesson, reservation.lesson_id, populate_existing=True)
                if lesson is None and reservation.status == "ready":
                    return {"status": "ready", "reservation_ids": [], "lesson_ids": []}
        if lesson is not None:
            if lesson.user_id != user_id:
                raise HTTPException(404, "课堂不存在")
            lesson_id = lesson.id
            # Match the scheduler's reservation -> lesson lock order.
            linked.extend(
                (
                    await db.execute(
                        select(LessonReservation)
                        .where(
                            LessonReservation.user_id == user_id,
                            LessonReservation.lesson_id == lesson_id,
                        )
                        .order_by(LessonReservation.id)
                        .with_for_update()
                    )
                )
                .scalars()
                .all()
            )
            if lesson.status not in ("preparing", "stopping", "failed"):
                return {"status": lesson.status, "reservation_ids": [], "lesson_ids": []}
            stopped = await db.execute(
                update(EasyLesson)
                .where(EasyLesson.id == lesson_id, EasyLesson.status.in_(("preparing", "stopping", "failed")))
                .values(status="stopping", progress_stage="stopping", progress_message="正在停止备课…")
            )
            if not stopped.rowcount:
                await db.refresh(lesson)
                return {"status": lesson.status, "reservation_ids": [], "lesson_ids": []}
        if lesson is not None:
            operations = await generation_jobs.resource_operations(
                db, user_id, component_key(lesson.ai_trace_key, "audio")
            )
            audio = next((op for op in operations if op.status == "reserved"), None)
            if audio is not None:
                await generation_jobs.finalize(db, user_id, audio.id, cancelled=not lesson.sections_finalized)
            await release_lesson(db, user_id, lesson.ai_trace_key)
        for linked_row in linked:
            await release_lesson(db, user_id, linked_row.ai_trace_key)
        reservation_ids = list({row.id for row in linked})
        for row in linked:
            row.status = "cancelled"
        await db.commit()
        generation_ids = {lesson_id} if lesson is not None else set()
        if lesson_tasks.owned_by(requested_id, user_id):
            generation_ids.add(requested_id)

    for generation_id in generation_ids:
        await lesson_tasks.cancel_and_wait(generation_id)
    # Delete only after Agent, TTS worker and outstanding writes have exited.
    storage = get_storage_backend()
    for generation_id in generation_ids:
        await storage.delete(f"{generation_id}.mp3")
        await storage.delete(f"{generation_id}.mp3.done")
    async with async_session_factory() as db:
        runs = list(
            (
                await db.execute(
                    select(LessonScheduleRun).where(
                        LessonScheduleRun.reservation_id.in_(reservation_ids),
                    )
                )
            ).scalars()
        )
        for run in runs:
            run.reservation_id = None
            run.result = "本次备课已停止"
        if runs:
            await db.execute(
                update(LessonSchedule)
                .where(LessonSchedule.id.in_([run.schedule_id for run in runs]))
                .values(last_result="本次备课已停止")
            )
        await db.flush()
        await db.execute(delete(LessonReservation).where(LessonReservation.id.in_(reservation_ids)))
        from app.services.chat_attachments import purge_lesson_files

        await purge_lesson_files(db, [lesson_id] if lesson_id else [])
        await db.execute(delete(EasyLesson).where(EasyLesson.id == lesson_id, EasyLesson.status == "stopping"))
        await db.commit()
    return {
        "status": "deleted",
        "reservation_ids": [str(value) for value in reservation_ids],
        "lesson_ids": list({str(requested_id), str(lesson_id)}),
    }


@worker_action("lesson-audio")
async def _prepare_lesson(lesson_id: UUID, duration_minutes: int = 5, requirements: str = "") -> None:
    async with async_session_factory() as db:
        row = await db.get(EasyLesson, lesson_id)
        if row is None:
            return
        user_id, key = row.user_id, component_key(row.ai_trace_key, "audio")
    async with generation_jobs.active_resource(user_id, key):
        await _prepare_lesson_inner(lesson_id, duration_minutes, requirements)


@worker_action("lesson-audio")
async def prepare_reserved_lesson_task(lesson_id: UUID, reservation_id: UUID) -> None:
    async with async_session_factory() as db:
        row = await db.get(EasyLesson, lesson_id)
        if row is None:
            return
        user_id, key = row.user_id, component_key(row.ai_trace_key, "audio")
    async with generation_jobs.active_resource(user_id, key):
        await _prepare_reserved_lesson_inner(lesson_id, reservation_id)
