"""为模型调用传递已接受的生成任务，校验归属和任务状态。"""

from contextlib import contextmanager
from contextvars import ContextVar
from uuid import UUID

current_generation_operation: ContextVar[tuple[str, UUID, bool] | None] = ContextVar(
    "generation_operation", default=None
)


@contextmanager
def use_generation_operation(*, user_id: UUID, operation_id: UUID, allow_settled: bool = False):
    operation_token = current_generation_operation.set((str(user_id), operation_id, allow_settled))
    try:
        yield
    finally:
        current_generation_operation.reset(operation_token)


REQUIRES_OPERATION_HEADER = "x-cablab-operation"
# 派生内容由持久化版本/日期缓存，频率不随用户刷新增长。
DERIVED_FUNCTION_POINTS = frozenset(
    {
        "text_embedding",
        "session_summary",
        "voice_chat_summary",
        "lesson_summary",
        "lesson_chat_summary",
        "dispute_summary",
        "card_chat_summary",
        "kp_snapshot_update",
        "user_profile_update",
        "resource_filter",
        "resource_discovery",
    }
)


class InactiveGenerationError(RuntimeError):
    """用户生成缺少已接受的服务意图；在供应商网络调用前拒绝。"""


async def assert_active_call(user_id: str) -> None:
    """调用前检查任务仍有效并记录调用次数，调用期间释放业务行锁。"""
    from sqlalchemy import update

    from app.core.database import async_session_factory
    from app.models.generation import GenerationOperation

    accepted = current_generation_operation.get()
    if accepted is None or accepted[0] != user_id:
        raise InactiveGenerationError("模型调用缺少已接受的生成任务")
    async with async_session_factory() as db:
        from app.services.generation_jobs import generation_jobs

        await generation_jobs.lock(db, UUID(user_id))
        row = await db.get(GenerationOperation, accepted[1])
        if row is None or str(row.user_id) != user_id:
            raise InactiveGenerationError("本次服务已停止")
        statuses = ("reserved", "settled") if accepted[2] else ("reserved",)
        claimed = await db.scalar(
            update(GenerationOperation)
            .where(
                GenerationOperation.id == accepted[1],
                GenerationOperation.user_id == UUID(user_id),
                GenerationOperation.status.in_(statuses),
            )
            .values(provider_calls=GenerationOperation.provider_calls + 1)
            .returning(GenerationOperation.id)
        )
        if claimed is None:
            raise InactiveGenerationError("本次服务已停止")
        await db.commit()


@contextmanager
def included_followup():
    """回合正常完成后继续已派发的后台任务，取消的回合不能再发起调用。"""
    accepted = current_generation_operation.get()
    if accepted is None:
        raise InactiveGenerationError("后台工作缺少已接受的生成任务")
    token = current_generation_operation.set((accepted[0], accepted[1], True))
    try:
        yield
    finally:
        current_generation_operation.reset(token)
