"""FastAPI 应用入口。

职责：
- 创建 FastAPI 应用实例
- 注册 CORS 中间件
- 挂载 API v1 路由
- 注册生命周期事件（启动 / 关闭）
- 全局异常处理器：AI 服务错误、AI 响应校验错误、JSON 解析错误、通用服务器错误
- 后台任务：自动过期已暂停超过 24 小时的会话、每周一自动调整计划、
  轻松一课预定调度器、内容摘要调度器（对答如流对话摘要 / 轻松一课内容摘要）
"""

import asyncio
import json
import logging
import os
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from openai import APIError
from starlette.middleware.base import BaseHTTPMiddleware

from app import __version__
from app.api.v1.auth import router as auth_router
from app.api.v1.chat_attachments import router as chat_attachments_router
from app.api.v1.debates import router as debates_router
from app.api.v1.disputes import router as disputes_router
from app.api.v1.easy_lessons import router as easy_lessons_router
from app.api.v1.guided_outlines import router as guided_outlines_router
from app.api.v1.health import router as health_router
from app.api.v1.history import router as history_router
from app.api.v1.knowledge_cards import router as knowledge_cards_router
from app.api.v1.knowledge_graph import router as graph_router
from app.api.v1.learning_materials import router as learning_materials_router
from app.api.v1.lesson_reservations import router as lesson_reservations_router
from app.api.v1.lesson_schedules import router as lesson_schedules_router
from app.api.v1.outline_edits import router as outline_edits_router
from app.api.v1.outlines import router as outlines_router
from app.api.v1.plans import router as plans_router
from app.api.v1.resources import router as resources_router
from app.api.v1.responses import router as responses_router
from app.api.v1.sessions import router as sessions_router
from app.api.v1.settings import router as settings_router
from app.api.v1.speech_input import router as speech_input_router
from app.api.v1.stats import router as stats_router
from app.api.v1.voice_chat_ws import router as voice_chat_ws_router
from app.core.clock import local_now
from app.core.config import get_settings
from app.core.database import async_session_factory
from app.core.logging_config import setup_logging
from app.services.agent_runner import AgentError
from app.services.ai_call import AIResponseError
from app.services.ai_tracing import TraceScopeMiddleware
from app.services.content_summary import summary_scheduler_loop
from app.services.knowledge_card import recover_all_stale_cards
from app.services.lesson_reservation_service import (
    LessonRequirementInvalidError,
    LessonReservationConflictError,
    LessonReservationInvalidError,
)
from app.services.lesson_scheduler import scheduler_loop
from app.services.model_resolver import FunctionPointNotConfiguredError

logger = logging.getLogger(__name__)
settings = get_settings()


async def _weekly_auto_adjust() -> None:
    """后台任务：为开启自动调整的计划执行每周比例调整（仅在周一执行）。"""
    if local_now().weekday() != 0:
        return  # 仅周一运行

    from sqlalchemy import select

    from app.core.database import async_session_factory
    from app.models.plan import Plan
    from app.services.plan_service import auto_adjust_ratio

    async with async_session_factory() as db:
        result = await db.execute(select(Plan).where(Plan.status == "active", Plan.auto_adjust_enabled.is_(True)))
        plans = list(result.scalars().all())
        for plan in plans:
            try:
                await auto_adjust_ratio(db, plan.id, plan.user_id)
            except Exception:
                logger.exception("计划 %s 的自动比例调整失败", plan.id)
        if plans:
            await db.commit()
            logger.info("自动调整了 %d 个计划的新旧题比例", len(plans))


async def _cleanup_expired_refresh_tokens() -> None:
    """清理过期已久且已撤销的刷新令牌记录。"""
    from app.services.token_service import cleanup_expired_tokens

    async with async_session_factory() as db:
        count = await cleanup_expired_tokens(db)
        await db.commit()
        if count:
            logger.info("清理了 %d 条过期刷新令牌", count)


async def _cleanup_guided_outline_drafts() -> None:
    """清理过期的 AI 引导式创建草稿(已放弃/已提交/长期闲置)。"""
    from app.services.guided_outline_service import cleanup_guided_drafts

    async with async_session_factory() as db:
        count = await cleanup_guided_drafts(db)
        if count:
            logger.info("清理了 %d 条过期引导草稿", count)


async def _background_loop() -> None:
    """每小时执行一次的后台任务循环。"""
    logger.info("后台任务循环已启动，周期 1 小时")
    while True:
        try:
            await asyncio.sleep(3600)  # 1 小时
            await _weekly_auto_adjust()
            await _cleanup_expired_refresh_tokens()
            await _cleanup_guided_outline_drafts()
        except asyncio.CancelledError:
            logger.info("后台任务循环收到取消信号，正在退出")
            break
        except Exception:
            logger.exception("后台任务执行异常")


async def _recovery_loop() -> None:
    from app.services.attachment_processing import process_storage_deletions, recover_orphan_attachments
    from app.services.generation_jobs import generation_jobs
    from app.services.summary_service import recover_session_summaries

    while True:
        try:
            await recover_orphan_attachments()
        except Exception:
            logger.exception("附件制作恢复失败")
        for recover in (
            generation_jobs.recover_speech_reservations,
            recover_session_summaries,
            process_storage_deletions,
        ):
            try:
                async with async_session_factory() as db:
                    await recover(db)
            except Exception:
                logger.exception("恢复任务失败: %s", recover.__name__)
        await asyncio.sleep(60)


@asynccontextmanager
async def _application_lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    """应用生命周期：启动和关闭钩子。"""
    settings.validate_auth_config()
    setup_logging()
    logger.info("应用启动：%s v%s", settings.app_name, __version__)
    logger.info("CORS 允许来源：%s", settings.cors_origins)

    # 确保音频存储目录存在
    os.makedirs(settings.storage_local_path, exist_ok=True)
    logger.info("音频存储目录: %s", settings.storage_local_path)

    await recover_all_stale_cards()  # 知识卡启动清扫: 重启后处理中行重派发
    recovery_task = asyncio.create_task(_recovery_loop())
    task = asyncio.create_task(_background_loop())
    reservation_task = asyncio.create_task(scheduler_loop())
    summary_task = asyncio.create_task(summary_scheduler_loop())
    from app.services.user_profile import profile_scheduler_loop

    profile_task = asyncio.create_task(profile_scheduler_loop())

    from app.services.resource_discovery import scheduler_loop as resource_scheduler

    resource_task = asyncio.create_task(resource_scheduler())
    from app.services.background_jobs import INTERNAL_SEARCH_TASKS, MATERIAL_TASK, run_queue

    resource_worker_task = asyncio.create_task(run_queue(tuple(INTERNAL_SEARCH_TASKS)))
    material_worker_task = asyncio.create_task(run_queue((MATERIAL_TASK,)))

    yield
    recovery_task.cancel()
    await asyncio.gather(recovery_task, return_exceptions=True)
    material_worker_task.cancel()
    await asyncio.gather(material_worker_task, return_exceptions=True)
    resource_worker_task.cancel()
    await asyncio.gather(resource_worker_task, return_exceptions=True)
    resource_task.cancel()
    await asyncio.gather(resource_task, return_exceptions=True)
    from app.services.lesson_visual import stop_visual_jobs

    await stop_visual_jobs()
    logger.info("应用正在关闭...")
    task.cancel()
    reservation_task.cancel()
    summary_task.cancel()
    profile_task.cancel()
    try:  # noqa: SIM105
        await task
    except asyncio.CancelledError:
        pass
    try:  # noqa: SIM105
        await reservation_task
    except asyncio.CancelledError:
        pass
    try:  # noqa: SIM105
        await summary_task
    except asyncio.CancelledError:
        pass
    try:  # noqa: SIM105
        await profile_task
    except asyncio.CancelledError:
        pass


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    async with _application_lifespan(app):
        yield


app = FastAPI(
    title=settings.app_name,
    version=__version__,
    lifespan=lifespan,
)


app.add_middleware(TraceScopeMiddleware)


# --- CORS 中间件 ---
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class AccessLogMiddleware(BaseHTTPMiddleware):
    """记录每个 HTTP 请求的 method、path、状态码和耗时。"""

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if path.endswith("/health"):
            return await call_next(request)

        start = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
        except asyncio.CancelledError:
            status = 499
            raise
        except Exception:
            status = 500
            raise
        finally:
            duration = (time.perf_counter() - start) * 1000
            logger.info("%s %s -> %d (%.1fms)", request.method, path, status, duration)

        return response


app.add_middleware(AccessLogMiddleware)


# --- 全局异常处理器 ---
@app.exception_handler(APIError)
async def openai_error_handler(_request: Request, exc: APIError) -> JSONResponse:
    logger.error("AI 服务调用异常：%s", exc)
    return JSONResponse(
        status_code=503,
        content={"detail": "AI 服务暂时不可用，请稍后重试"},
    )


@app.exception_handler(AIResponseError)
async def ai_response_error_handler(_request: Request, exc: AIResponseError) -> JSONResponse:
    logger.error("AI 响应校验失败：%s", exc)
    return JSONResponse(
        status_code=502,
        content={"detail": "AI 响应格式不符合要求，请重试"},
    )


@app.exception_handler(FunctionPointNotConfiguredError)
async def function_point_not_configured_handler(
    _request: Request, exc: FunctionPointNotConfiguredError
) -> JSONResponse:
    logger.error("功能点模型未配置：%s", exc)
    return JSONResponse(
        status_code=503,
        content={"code": "AI_MODEL_NOT_CONFIGURED", "detail": "该功能的 AI 模型未配置，请联系管理员"},
    )


@app.exception_handler(json.JSONDecodeError)
async def json_decode_error_handler(_request: Request, exc: json.JSONDecodeError) -> JSONResponse:
    logger.error("AI 响应 JSON 解析失败：%s", exc)
    return JSONResponse(
        status_code=502,
        content={"detail": "AI 响应格式错误，请重试"},
    )


@app.exception_handler(AgentError)
async def agent_error_handler(_request: Request, exc: AgentError) -> JSONResponse:
    logger.error("Agent loop failed: %s", exc)
    return JSONResponse(
        status_code=502,
        content={"detail": "AI agent execution failed, please retry"},
    )


@app.exception_handler(LessonRequirementInvalidError)
async def lesson_requirement_invalid_handler(_request: Request, exc: LessonRequirementInvalidError) -> JSONResponse:
    return JSONResponse(
        status_code=400,
        content={
            "code": "LESSON_REQUIREMENT_INVALID",
            "detail": exc.reason or "这还不像一条课堂要求，换个说法再试试吧。",
            "suggestion": exc.suggestion,
        },
    )


@app.exception_handler(LessonReservationConflictError)
async def lesson_reservation_conflict_handler(_request: Request, exc: LessonReservationConflictError) -> JSONResponse:
    return JSONResponse(
        status_code=409,
        content={"code": exc.code, "detail": exc.detail},
    )


@app.exception_handler(LessonReservationInvalidError)
async def lesson_reservation_invalid_handler(_request: Request, exc: LessonReservationInvalidError) -> JSONResponse:
    return JSONResponse(
        status_code=400,
        content={"code": exc.code, "detail": exc.detail},
    )


@app.exception_handler(Exception)
async def generic_error_handler(_request: Request, exc: Exception) -> JSONResponse:
    logger.exception("未捕获的服务器异常")
    return JSONResponse(
        status_code=500,
        content={"detail": "服务器内部错误"},
    )


# --- 路由挂载 ---
logger.debug("正在挂载 API 路由...")
app.include_router(health_router, prefix=settings.api_prefix)
app.include_router(auth_router, prefix=settings.api_prefix)

app.include_router(outlines_router, prefix=settings.api_prefix)
app.include_router(guided_outlines_router, prefix=settings.api_prefix)
app.include_router(chat_attachments_router, prefix=settings.api_prefix)
app.include_router(learning_materials_router, prefix=settings.api_prefix)
app.include_router(outline_edits_router, prefix=settings.api_prefix)
app.include_router(plans_router, prefix=settings.api_prefix)
app.include_router(sessions_router, prefix=settings.api_prefix)
app.include_router(responses_router, prefix=settings.api_prefix)
app.include_router(disputes_router, prefix=settings.api_prefix)
app.include_router(settings_router, prefix=settings.api_prefix)
app.include_router(stats_router, prefix=settings.api_prefix)
app.include_router(history_router, prefix=settings.api_prefix)
app.include_router(graph_router, prefix=settings.api_prefix)
app.include_router(knowledge_cards_router, prefix=settings.api_prefix)
app.include_router(debates_router, prefix=settings.api_prefix)
app.include_router(voice_chat_ws_router, prefix=settings.api_prefix)
app.include_router(speech_input_router, prefix=settings.api_prefix)
app.include_router(easy_lessons_router, prefix=settings.api_prefix)
app.include_router(resources_router, prefix=settings.api_prefix)
app.include_router(lesson_reservations_router, prefix=settings.api_prefix)
app.include_router(lesson_schedules_router, prefix=settings.api_prefix)
logger.info("共挂载 %d 个路由模块", 30)
