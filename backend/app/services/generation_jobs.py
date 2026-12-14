"""保护生成任务的幂等性、取消和分段交付。"""

import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import clock
from app.core.clock import now
from app.core.generation_context import use_generation_operation
from app.models.generation import GenerationOperation
from app.models.user import User


class GenerationJobs:
    async def lock_action(self, db: AsyncSession, scope: str, resource_id: UUID) -> None:
        acquired = await db.scalar(
            select(
                func.pg_try_advisory_xact_lock(
                    func.hashtextextended(f"{scope}:{resource_id}", 903715),
                )
            )
        )
        if not acquired:
            raise HTTPException(409, "上一轮仍在处理，请稍候")

    @asynccontextmanager
    async def active_resource(self, user_id: UUID, key: str, *, allow_settled: bool = False):
        from app.core.database import async_session_factory

        async with async_session_factory() as db:
            operations = await self.resource_operations(db, user_id, key)
            accepted = next(
                (op for op in operations if op.status == "reserved" or (allow_settled and op.status == "settled")), None
            )
            if accepted is None:
                raise HTTPException(409, "本次服务尚未准备好，请重新开始")
        with use_generation_operation(user_id=user_id, operation_id=accepted.id, allow_settled=allow_settled):
            yield

    async def resource_operations(self, db: AsyncSession, user_id: UUID, key: str) -> list[GenerationOperation]:
        return list(
            (
                await db.scalars(
                    select(GenerationOperation)
                    .where(
                        GenerationOperation.user_id == user_id,
                        or_(
                            GenerationOperation.request_key == key,
                            GenerationOperation.request_key.startswith(key + ":retry:", autoescape=True),
                        ),
                    )
                    .execution_options(populate_existing=True)
                )
            ).all()
        )

    async def reserve_attempt(
        self, db: AsyncSession, user_id: UUID, feature: str, key: str, **kwargs
    ) -> GenerationOperation:
        await self.lock(db, user_id)
        previous = await self.resource_operations(db, user_id, key)
        live = next((op for op in previous if op.status != "released"), None)
        if live is not None:
            if live.feature != feature or live.context_json != (kwargs.get("context") or {}):
                raise HTTPException(409, "请求内容已变化，请重新提交")
            return live
        attempt_key = key + f":retry:{len(previous)}" if previous else key
        return await self.reserve(db, user_id, feature, attempt_key, **kwargs)

    async def finish_resource(
        self, db: AsyncSession, user_id: UUID, key: str, *, cancelled: bool = False, failed: bool = False
    ) -> None:
        await self.lock(db, user_id)
        operations = await self.resource_operations(db, user_id, key)
        operation = next((op for op in operations if op.status == "reserved"), None)
        if operation is not None:
            operation.failed = operation.failed or (failed and operation.provider_calls > 0)
            await self.finalize(db, user_id, operation.id, cancelled=cancelled)

    async def require_active(self, db: AsyncSession, user_id: UUID, key: str) -> None:
        operations = await self.resource_operations(db, user_id, key)
        if not any(op.status == "reserved" for op in operations):
            raise HTTPException(409, "本次服务尚未准备好，请重新开始")

    async def completed(self, db: AsyncSession, user_id: UUID, request_key: str, context: dict) -> bool:
        operation = await db.scalar(
            select(GenerationOperation)
            .where(
                GenerationOperation.user_id == user_id,
                GenerationOperation.status == "settled",
                or_(
                    GenerationOperation.request_key == request_key,
                    GenerationOperation.request_key.startswith(request_key + ":retry:", autoescape=True),
                ),
            )
            .limit(1)
        )
        if operation is not None and operation.context_json != context:
            raise HTTPException(409, "请求内容已变化，请重新提交")
        return operation is not None

    async def lock(self, db: AsyncSession, user_id: UUID) -> None:
        with db.no_autoflush:
            await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(str(user_id), 903714))))

    async def reserve(
        self, db: AsyncSession, user_id: UUID, feature: str, request_key: str, *, context: dict | None = None
    ) -> GenerationOperation:
        await self.lock(db, user_id)
        previous = await db.scalar(
            select(GenerationOperation).where(
                GenerationOperation.user_id == user_id, GenerationOperation.request_key == request_key
            )
        )
        if previous:
            if previous.feature != feature or previous.context_json != (context or {}):
                raise HTTPException(409, "请求内容已变化，请重新提交")
            return previous
        if await db.scalar(select(User.is_banned).where(User.id == user_id)):
            raise HTTPException(403, "账号已被封禁")
        operation = GenerationOperation(
            user_id=user_id,
            feature=feature,
            request_key=request_key,
            context_json=context or {},
            accepted_at=clock.real_now(),
            status="reserved",
        )
        db.add(operation)
        await db.flush()
        return operation

    async def finalize(
        self, db: AsyncSession, user_id: UUID, operation_id: UUID, *, cancelled: bool = False
    ) -> GenerationOperation:
        await self.lock(db, user_id)
        operation = await db.scalar(
            select(GenerationOperation)
            .where(GenerationOperation.id == operation_id, GenerationOperation.user_id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if operation is None:
            raise HTTPException(404, "生成记录不存在")
        status = "released" if cancelled else "settled"
        if operation.status != "reserved" and operation.status != status:
            raise HTTPException(409, "该任务已经结束")
        if operation.status == "reserved":
            operation.status = status
            operation.completed_at = now()
            await db.flush()
        return operation

    async def release(self, db: AsyncSession, user_id: UUID, operation_id: UUID, *, failed: bool = False) -> None:
        await self.lock(db, user_id)
        operation = await db.scalar(
            select(GenerationOperation)
            .where(
                GenerationOperation.id == operation_id,
                GenerationOperation.user_id == user_id,
            )
            .execution_options(populate_existing=True)
        )
        if operation is not None and operation.status == "reserved":
            operation.failed = operation.failed or (failed and operation.provider_calls > 0)
            await self.finalize(db, user_id, operation_id, cancelled=True)

    async def recover_speech_reservations(self, db: AsyncSession) -> None:
        # 转写有 80 秒硬时限。仅释放仍未结算的独立语音输入；结算先于最终文本发送。
        observed = clock.real_now()
        cutoff = observed - timedelta(minutes=5)
        # 旧记录可能没有接收时间。首次观察时开始宽限，避免误退仍在线的旧连接。
        await db.execute(
            update(GenerationOperation)
            .where(
                GenerationOperation.feature == "speech_input",
                GenerationOperation.status == "reserved",
                GenerationOperation.accepted_at.is_(None),
            )
            .values(accepted_at=observed)
        )
        rows = (
            await db.execute(
                select(GenerationOperation.id, GenerationOperation.user_id)
                .where(
                    GenerationOperation.feature == "speech_input",
                    GenerationOperation.status == "reserved",
                    GenerationOperation.accepted_at < cutoff,
                )
                .order_by(GenerationOperation.created_at, GenerationOperation.id)
                .limit(200)
            )
        ).all()
        await db.commit()
        for operation_id, user_id in rows:
            await self.release(db, user_id, operation_id)
            await db.commit()

    async def rollback_and_release(
        self, db: AsyncSession, user_id: UUID, operation_id: UUID, *, failed: bool = False
    ) -> None:
        """取消请求也必须完成补偿；连续取消不能截断数据库回滚和释放。"""

        async def compensate():
            await db.rollback()
            await self.release(db, user_id, operation_id, failed=failed)
            await db.commit()

        cleanup = asyncio.create_task(compensate())
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                continue
        cleanup.result()

    @asynccontextmanager
    async def run(
        self,
        db: AsyncSession,
        user_id: UUID,
        feature: str,
        request_key: str,
        *,
        accepted_operation_id: UUID | None = None,
        **kwargs,
    ):
        """包围完整业务操作；成功结果和结算在同一事务，失败释放已持久化的预留。"""
        await self.lock(db, user_id)
        previous = list(
            (
                await db.scalars(
                    select(GenerationOperation)
                    .where(
                        GenerationOperation.user_id == user_id,
                        or_(
                            GenerationOperation.request_key == request_key,
                            GenerationOperation.request_key.startswith(request_key + ":retry:", autoescape=True),
                        ),
                    )
                    .execution_options(populate_existing=True)
                )
            ).all()
        )
        accepted = next((op for op in previous if op.id == accepted_operation_id and op.status == "reserved"), None)
        if accepted_operation_id is not None and accepted is None:
            raise HTTPException(409, "本次操作已结束，请刷新查看")
        if any(op.status != "released" and op is not accepted for op in previous):
            raise HTTPException(409, "本次操作正在处理或已完成，请刷新查看")
        if accepted is not None:
            # 仅由持有跨进程服务锁的执行器接续已接受的消息，普通调用仍拒绝并发重入。
            operation = await self.reserve(db, user_id, feature, accepted.request_key, **kwargs)
        else:
            if previous:
                original = previous[0]
                if original.feature != feature or original.context_json != (kwargs.get("context") or {}):
                    raise HTTPException(409, "请求内容已变化，请重新提交")
                request_key += f":retry:{len(previous)}"
            operation = await self.reserve(db, user_id, feature, request_key, **kwargs)
        operation_id = operation.id
        if operation.status != "reserved":
            raise HTTPException(409, "本次操作已完成，请刷新查看")
        await db.commit()
        try:
            with use_generation_operation(user_id=user_id, operation_id=operation_id):
                yield operation
            await self.finalize(db, user_id, operation_id)
            await db.commit()
        except BaseException as exc:
            await self.rollback_and_release(
                db,
                user_id,
                operation_id,
                failed=not isinstance(exc, asyncio.CancelledError) and getattr(exc, "generation_failure", True),
            )
            raise


generation_jobs = GenerationJobs()
