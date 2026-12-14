"""轻松一课 API 路由。

提供课堂准备、状态查询、详情获取、音频流式播放和完成检查接口。
"""

import logging
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.easy_lesson import EasyLesson
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.user import User
from app.schemas.lesson_chat import LessonChatRequest, LessonChatResponse
from app.services import easy_lesson_service, lesson_chat
from app.services.lesson_visual_manifest import visual_assets, visual_revision
from app.services.storage import get_storage_backend

logger = logging.getLogger(__name__)


router = APIRouter(prefix="/easy-lessons", tags=["easy-lessons"])


class PrepareLessonRequest(BaseModel):
    request_id: UUID

    """启动课堂准备请求。

    新客户端发 kp_ids (多知识点合并课堂, 首个为主知识点);
    旧客户端仍发 kp_id — 两者恰好传其一 (服务端为最终校验权威)。
    """

    kp_id: UUID | None = None
    kp_ids: list[UUID] | None = Field(default=None, min_length=1, max_length=10)
    outline_id: UUID
    duration_minutes: int = 5
    requirements: str = Field(default="", max_length=100)

    @model_validator(mode="after")
    def _check_one_of(self) -> "PrepareLessonRequest":
        if bool(self.kp_id) == bool(self.kp_ids):
            raise ValueError("kp_id 与 kp_ids 必须恰好传一个")
        return self

    @property
    def resolved_kp_ids(self) -> list[UUID]:
        return list(self.kp_ids) if self.kp_ids else [self.kp_id]  # type: ignore[list-item]


class PrepareLessonResponse(BaseModel):
    """课堂准备响应。"""

    lesson_id: str
    status: str


class LessonStatusResponse(BaseModel):
    """课堂状态响应。"""

    status: str
    preparing_lesson_id: str | None = None
    preparing_kp_ids: list[str] = []
    preparing_progress: int | None = None
    preparing_stage: str | None = None
    preparing_message: str | None = None
    preparing_sections_finalized: int = 0
    preparing_total_sections: int | None = None
    preparing_audio_size: int = 0
    today_ready_kp_ids: list[str] = []
    today_ready_lessons: list[dict] = []
    today_total_count: int = 0
    reservations: list[dict] = []


class LessonDetailResponse(BaseModel):
    """课堂详情响应。"""

    id: str
    kp_id: str
    kp_title: str
    # 多知识点课堂: 全量列表 (单数 kp_id/kp_title 保留为主知识点, 兼容旧客户端)
    kp_ids: list[str] = []
    kp_titles: list[str] = []
    outline_domain: str
    outline_id: str
    status: str
    presentation_mode: str = "audio"
    visual_status: str = "not_requested"
    visual_error: str | None = None
    visual_progress: str | None = None
    visual_revision: str | None = None
    script_text: str | None = None
    word_count: int | None = None
    duration_seconds: int | None = None
    lesson_date: str
    # 首次听完时间 (未听完为 None); 前端据此给本地音频缓存打"已听"保留标记
    listened_at: datetime | None = None
    sections_finalized: int = 0
    total_sections: int | None = None
    audio_size_bytes: int = 0


class ListenedLessonItem(BaseModel):
    """听过列表单项。"""

    lesson_id: str
    kp_id: str
    kp_title: str
    kp_ids: list[str] = []
    kp_titles: list[str] = []
    duration_seconds: int | None = None
    listened_at: datetime
    lesson_date: str


class LibraryLessonItem(ListenedLessonItem):
    presentation_mode: str = "audio"
    visual_status: str = "not_requested"
    id: str
    lesson_id: str | None = None
    status: str
    created_at: datetime
    listened_at: datetime | None = None
    audio_completed_at: datetime | None = None
    playback_started_at: datetime | None = None


class LibraryLessonsResponse(BaseModel):
    items: list[LibraryLessonItem]
    total: int
    offset: int
    limit: int


class ListenedLessonsResponse(BaseModel):
    """听过列表响应 (分页约定同 HistoryListResponse)。"""

    items: list[ListenedLessonItem]
    total: int
    offset: int
    limit: int


class AudioCheckResponse(BaseModel):
    """音频完成检查响应。"""

    is_complete: bool
    audio_size_bytes: int
    sections_finalized: int
    total_sections: int | None = None
    # 已落库的时间轴 beat 数 (流式播放时前端据此增量拉取 /timeline?after_beat=N)
    timeline_beats: int = 0


class TimelineSentence(BaseModel):
    """时间轴单句 (全局秒)。"""

    text: str
    start: float
    end: float


class TimelineBeat(BaseModel):
    """时间轴单段 (一次 TTS 合成的口语段落)。"""

    text: str
    start: float
    end: float
    beat_id: str | None = None
    section_id: str | None = None
    # 字幕事件缺失时为空 (前端退化为段落级高亮)
    sentences: list[TimelineSentence] = []


class LessonTimelineResponse(BaseModel):
    """播放时间轴响应 (同步文稿高亮)。

    beats 为 after_beat 之后的增量切片; 生成完成后全量静态, 前端可长期缓存。
    旧课堂无时间轴时 beats 为空 (前端回落静态文稿展示)。
    """

    version: int = 1
    beats: list[TimelineBeat]
    total_beats: int
    is_complete: bool


@router.post("/prepare", response_model=PrepareLessonResponse)
async def prepare_lesson(
    body: PrepareLessonRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> PrepareLessonResponse:
    """启动课堂准备 (支持多知识点合并课堂)。

    如果今日已有覆盖任一所选知识点的课堂 (preparing/ready), 直接返回现有记录。
    否则创建新记录并启动后台 AI 生成 + TTS 合成任务。
    """
    lesson = await easy_lesson_service.start_lesson_preparation(
        db=db,
        user=current_user,
        request_id=body.request_id,
        kp_ids=body.resolved_kp_ids,
        outline_id=body.outline_id,
        duration_minutes=body.duration_minutes,
        requirements=body.requirements,
    )
    return PrepareLessonResponse(
        lesson_id=str(lesson.id),
        status=lesson.status,
    )


class StopLessonRequest(BaseModel):
    reservation_id: UUID | None = None


@router.post("/{lesson_id}/stop")
async def stop_preparation(
    lesson_id: UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    body: StopLessonRequest | None = None,
) -> dict:
    """停止生成并等待所有任务退出，随后删除未完成课堂。"""
    try:
        return await easy_lesson_service.stop_lesson_preparation(
            current_user.id, lesson_id, body.reservation_id if body else None
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("停止课堂未完成: %s", lesson_id)
        raise HTTPException(503, "停止尚未完成，请稍后重试") from exc


@router.get("/status", response_model=LessonStatusResponse)
async def get_status(
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> LessonStatusResponse:
    """查询当前用户的轻松一课状态。

    返回:
    - status: idle / preparing / ready
    - preparing_lesson_id: 正在准备的课堂 ID
    - preparing_sections_finalized: 已定稿的节数
    - today_ready_kp_ids: 今日已就绪的知识点 ID 列表
    - today_ready_lessons: 今日已就绪的课堂列表 [{kp_id, lesson_id}]
    """
    result = await easy_lesson_service.get_lesson_status(db, current_user)
    return LessonStatusResponse(**result)


@router.get("/library", response_model=LibraryLessonsResponse)
async def list_library(
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
    include_failed: bool = Query(default=False),
):
    return await easy_lesson_service.list_listened_lessons(
        db, current_user.id, offset=offset, limit=limit, library=True, include_failed=include_failed
    )


@router.post("/{lesson_id}/playback-started")
async def playback_started(
    lesson_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    from sqlalchemy import update

    from app.core.clock import now

    await db.execute(
        update(EasyLesson)
        .where(
            EasyLesson.id == lesson_id, EasyLesson.user_id == current_user.id, EasyLesson.playback_started_at.is_(None)
        )
        .values(playback_started_at=now())
    )
    return {"ok": True}


@router.get("/listened", response_model=ListenedLessonsResponse)
async def list_listened_lessons(
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
) -> ListenedLessonsResponse:
    """分页查询已听完的课堂 (听过列表, 最新在前)。

    注意: 本路由必须声明在 GET /{lesson_id} 之前, 否则字面量路径会被
    UUID 路径参数吞掉导致 422。
    """
    data = await easy_lesson_service.list_listened_lessons(db, current_user.id, offset=offset, limit=limit)
    return ListenedLessonsResponse(**data)


@router.get("/{lesson_id}", response_model=LessonDetailResponse)
async def get_lesson_detail(
    lesson_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> LessonDetailResponse:
    """获取课堂详情, 包含文稿文本（渐进式：preparing 状态返回已定稿部分）。"""
    lesson = await easy_lesson_service.get_lesson_detail(db, current_user.id, lesson_id)
    if lesson is None:
        raise HTTPException(status_code=404, detail="课堂不存在")

    # Fetch KP titles (all lesson KPs) and outline domain
    all_kp_ids = lesson.effective_kp_ids
    kp_result = await db.execute(
        select(KnowledgePoint.id, KnowledgePoint.title).where(KnowledgePoint.id.in_(all_kp_ids))
    )
    title_map = {**lesson.archived_kp_titles, **{row.id: row.title for row in kp_result.all()}}
    kp_title = title_map.get(lesson.source_kp_id) or "未知知识点"
    kp_titles = [t for t in (title_map.get(kid, "") for kid in all_kp_ids) if t]

    outline_result = await db.execute(select(Outline.domain).where(Outline.id == lesson.outline_id))
    outline_domain = outline_result.scalar_one_or_none() or (lesson.archive_context or {}).get(
        "outline_domain", "未知领域"
    )

    return LessonDetailResponse(
        id=str(lesson.id),
        kp_id=str(lesson.source_kp_id),
        kp_title=kp_title,
        kp_ids=[str(kid) for kid in all_kp_ids],
        kp_titles=kp_titles,
        outline_domain=outline_domain,
        outline_id=str(lesson.source_outline_id),
        status=lesson.status,
        presentation_mode=lesson.presentation_mode,
        visual_status=lesson.visual_status,
        visual_error=lesson.visual_error,
        visual_progress=lesson.visual_progress,
        visual_revision=visual_revision(lesson.visual_manifest) if lesson.visual_status == "ready" else None,
        script_text=lesson.script_text,
        word_count=lesson.word_count,
        duration_seconds=lesson.duration_seconds,
        lesson_date=str(lesson.lesson_date),
        listened_at=lesson.listened_at,
        sections_finalized=lesson.sections_finalized,
        total_sections=lesson.total_sections,
        audio_size_bytes=lesson.audio_size_bytes,
    )


@router.get("/{lesson_id}/audio-check", response_model=AudioCheckResponse)
async def check_audio_complete(
    lesson_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> AudioCheckResponse:
    """检查音频生成进度和完成状态。

    前端轮询此接口以判断:
    - 是否有新的音频数据可拉取
    - 音频是否已全部生成完毕 (.done 标记)
    """
    lesson = await easy_lesson_service.get_lesson_detail(db, current_user.id, lesson_id)
    if lesson is None:
        raise HTTPException(status_code=404, detail="课堂不存在")

    timeline_beats = len((lesson.timeline_json or {}).get("beats", []))
    return AudioCheckResponse(
        is_complete=lesson.status == "ready",
        audio_size_bytes=lesson.audio_size_bytes,
        sections_finalized=lesson.sections_finalized,
        total_sections=lesson.total_sections,
        timeline_beats=timeline_beats,
    )


@router.get("/{lesson_id}/timeline", response_model=LessonTimelineResponse)
async def get_lesson_timeline(
    lesson_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    after_beat: Annotated[int, Query(ge=0)] = 0,
) -> LessonTimelineResponse:
    """获取播放时间轴 (句级时间戳, 同步文稿高亮用)。

    - 完整播放: 一次性取全量 (生成完成后静态, 前端随音频一起缓存);
    - 流式播放: audio-check 的 timeline_beats 增长时用 after_beat 拉增量;
    - 旧课堂无时间轴: beats 为空, 前端回落静态文稿展示。
    """
    lesson = await easy_lesson_service.get_lesson_detail(db, current_user.id, lesson_id)
    if lesson is None:
        raise HTTPException(status_code=404, detail="课堂不存在")

    data = lesson.timeline_json or {}
    all_beats = data.get("beats") or []
    return LessonTimelineResponse(
        version=data.get("version", 1),
        beats=all_beats[after_beat:],
        total_beats=len(all_beats),
        is_complete=lesson.status == "ready",
    )


class LessonCompleteRequest(BaseModel):
    """听完上报请求体 — 前端覆盖率判定结果, 仅用于审计日志。"""

    covered_ratio: float | None = Field(default=None, ge=0.0, le=1.0)
    covered_seconds: float | None = Field(default=None, ge=0.0)
    duration_seconds: float | None = Field(default=None, ge=0.0)


@router.post("/{lesson_id}/complete")
async def mark_completed(
    lesson_id: UUID,
    payload: LessonCompleteRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> dict:
    """标记课堂为已听完 (幂等)。

    前端通过"播放区间覆盖率"判定用户真正听完了音频 (覆盖率阈值随音频
    总时长自适应, 约 90%-95%) 后调用本接口。首次调用写入 listened_at
    并保存学习接触记录；重复调用保持幂等。

    listened_at 的语义即"听完": UI 的 NEW 徽标 / 写作 Agent 的已收听
    上下文 / 内容摘要定时任务的闸门都以它为准。
    """
    from app.core.clock import local_now

    lesson = await easy_lesson_service.get_lesson_detail(db, current_user.id, lesson_id)
    if lesson is None:
        raise HTTPException(status_code=404, detail="课堂不存在")
    if lesson.status != "ready":
        raise HTTPException(status_code=409, detail="课堂尚未生成完成，无法标记听完")
    if lesson.listened_at is not None:
        # 幂等: 已听完过 (可能来自其他设备或本地 checkpoint 丢失后的重听)
        return {"ok": True, "already": True}

    listened_at = local_now()
    lesson.listened_at = listened_at
    from app.services.learning import record_exposure

    for kp_id in sorted(lesson.effective_kp_ids, key=str):
        await record_exposure(db, current_user.id, kp_id, f"lesson:{lesson.id}")
    await db.commit()
    logger.info(
        "课堂听完上报: lesson=%s, user=%s, 覆盖率=%s (%s/%s 秒)",
        lesson_id,
        current_user.id,
        f"{payload.covered_ratio:.3f}" if payload.covered_ratio is not None else "-",
        payload.covered_seconds,
        payload.duration_seconds,
    )
    return {"ok": True, "already": False}


@router.get("/{lesson_id}/audio", response_model=None)
async def get_lesson_audio(
    lesson_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> RedirectResponse | FileResponse:
    """获取课堂音频文件 (MP3)。

    渐进式音频:
    - preparing 状态: 返回当前已追加的部分音频的签名 URL (前端用 Range GET 拉取)
    - ready 状态: 返回完整音频的签名 URL (与原有行为一致)

    OSS 模式下返回 302 跳转到带签名的临时 URL。
    本地模式下直接返回 FileResponse。
    """
    lesson = await easy_lesson_service.get_lesson_detail(db, current_user.id, lesson_id)
    if lesson is None:
        raise HTTPException(status_code=404, detail="课堂不存在")
    if lesson.audio_filename is None:
        raise HTTPException(status_code=404, detail="音频文件不存在")
    # preparing 状态下需要至少有部分音频数据; ready 状态兼容旧记录 (audio_size_bytes=0)
    if lesson.status == "preparing" and lesson.audio_size_bytes == 0:
        raise HTTPException(status_code=400, detail="音频尚未生成")

    storage = get_storage_backend()
    download_url = await storage.get_download_url(lesson.audio_filename)

    if download_url is not None:
        logger.info(
            "返回音频签名 URL: lesson=%s, status=%s, audio_size=%d",
            lesson_id,
            lesson.status,
            lesson.audio_size_bytes,
        )
        return RedirectResponse(url=download_url)

    local_path = storage.get_local_path(lesson.audio_filename)
    if local_path is None:
        raise HTTPException(status_code=404, detail="音频文件不存在")

    logger.info(
        "返回本地音频文件: lesson=%s, status=%s, path=%s",
        lesson_id,
        lesson.status,
        local_path,
    )
    return FileResponse(
        path=local_path,
        media_type="audio/mpeg",
        filename=f"lesson_{lesson_id}.mp3",
    )


@router.get("/{lesson_id}/chat", response_model=LessonChatResponse)
async def get_lesson_chat(
    lesson_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    await lesson_chat.owned_lesson(db, user.id, lesson_id)
    return await lesson_chat.payload(db, user.id, lesson_id)


@router.post("/{lesson_id}/chat", response_model=LessonChatResponse)
async def send_lesson_chat(
    lesson_id: UUID,
    body: LessonChatRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    return await lesson_chat.chat(db, user.id, lesson_id, body)


@router.get("/{lesson_id}/visual")
async def get_visual(
    lesson_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    import copy

    lesson = await easy_lesson_service.get_lesson_detail(db, current_user.id, lesson_id)
    if lesson is None:
        raise HTTPException(404, "课堂不存在")
    manifest = copy.deepcopy(lesson.visual_manifest) if lesson.visual_status == "ready" else None
    if manifest:
        manifest["revision"] = visual_revision(manifest)
        keys = {key: asset_id for asset_id, key in visual_assets(manifest).items()}
        for scene in manifest["scenes"]:
            scene["image_url"] = f"easy-lessons/{lesson_id}/visual/assets/{keys[scene.pop('image_key')]}"
            for part in scene["parts"]:
                part["mask_url"] = f"easy-lessons/{lesson_id}/visual/assets/{keys[part.pop('mask_key')]}"
                if part.get("image_key"):
                    part["image_url"] = f"easy-lessons/{lesson_id}/visual/assets/{keys[part.pop('image_key')]}"
    return {
        "status": lesson.visual_status,
        "error": lesson.visual_error,
        "progress": lesson.visual_progress,
        "manifest": manifest,
    }


@router.get("/{lesson_id}/visual/assets/{asset_id}")
async def get_visual_asset(
    lesson_id: UUID,
    asset_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    lesson = await easy_lesson_service.get_lesson_detail(db, current_user.id, lesson_id)
    if lesson is None or lesson.visual_status != "ready":
        raise HTTPException(404, "图解不存在")
    key = visual_assets(lesson.visual_manifest or {}).get(asset_id)
    if key is None:
        raise HTTPException(404, "图解资源不存在")
    storage = get_storage_backend()
    if url := await storage.get_download_url(key):
        return RedirectResponse(url)
    path = storage.get_local_path(key)
    if not path:
        raise HTTPException(404, "图解资源不存在")
    from pathlib import Path

    if not Path(path).is_file():
        raise HTTPException(404, "图解资源不存在")
    return FileResponse(
        path, media_type="image/png", headers={"Cache-Control": "private, max-age=3600", "Vary": "Authorization"}
    )


@router.post("/{lesson_id}/visual/retry")
async def retry_visual(
    lesson_id: UUID,
    current_user: Annotated[User, Depends(get_current_user)],
):
    from app.services.lesson_visual import retry_visual as retry

    await retry(current_user.id, lesson_id)
    return {"ok": True}


@router.post("/{lesson_id}/visual/cancel")
async def cancel_visual(
    lesson_id: UUID,
    current_user: Annotated[User, Depends(get_current_user)],
):
    from app.services.lesson_visual import cancel_visual as cancel

    await cancel(current_user.id, lesson_id)
    return {"ok": True}
