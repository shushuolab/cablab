"""跨提交的服务互斥。独立连接只持有任务 advisory lock，不锁账本或业务行。"""

import asyncio
import inspect
from contextlib import asynccontextmanager
from contextvars import ContextVar
from functools import wraps

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.database import engine

_guard_engine = create_async_engine(engine.url, poolclass=NullPool)
_guards = async_sessionmaker(_guard_engine)
_owned: ContextVar[frozenset[tuple[str, int]]] = ContextVar("generation_action_guards", default=frozenset())


class ActionBusyError(HTTPException):
    def __init__(self):
        super().__init__(409, "上一轮仍在处理，请稍候")


def worker_action(scope: str, resource=None):
    """多进程只能有一个任务执行模型；另一个派发器安静退出。"""

    def decorate(function):
        signature = inspect.signature(function)

        @wraps(function)
        async def wrapped(identity, *args, **kwargs):
            key = identity if resource is None else resource(signature.bind(identity, *args, **kwargs).arguments)
            try:
                async with action_guard(scope, key):
                    return await function(identity, *args, **kwargs)
            except ActionBusyError:
                return None

        return wrapped

    return decorate


@asynccontextmanager
async def action_guard(scope: str, identity):
    key = f"{scope}:{identity}"
    owner = (key, id(asyncio.current_task()))
    if owner in _owned.get():
        yield
        return
    # NullPool 避免测试事件循环间复用 asyncpg 连接；不同资源不共享并发额度。
    async with _guards() as db:
        acquired = await db.scalar(select(func.pg_try_advisory_xact_lock(func.hashtextextended(key, 903717))))
        if not acquired:
            raise ActionBusyError()
        token = _owned.set(_owned.get() | {owner})
        try:
            yield
        finally:
            _owned.reset(token)
            await db.rollback()


async def action_running(scope: str, identity) -> bool:
    key = f"{scope}:{identity}"
    if (key, id(asyncio.current_task())) in _owned.get():
        return True
    async with _guards() as db:
        return not await db.scalar(select(func.pg_try_advisory_xact_lock(func.hashtextextended(key, 903717))))


def serialized_action(scope: str, parameter: str):
    def decorate(function):
        signature = inspect.signature(function)

        @wraps(function)
        async def wrapped(*args, **kwargs):
            values = signature.bind(*args, **kwargs).arguments
            await values["db"].commit()
            async with action_guard(scope, values[parameter]):
                return await function(*args, **kwargs)

        return wrapped

    return decorate


async def any_actions_running(actions: list[tuple[str, str]]) -> bool:
    """一次连接检查同一批制作任务；试取锁永不等待，退出即释放探测锁。"""
    from sqlalchemy import text

    keys = [f"{scope}:{identity}" for scope, identity in actions]
    owned = _owned.get()
    if any((key, id(asyncio.current_task())) in owned for key in keys):
        return True
    async with _guards() as db:
        return bool(
            await db.scalar(
                text(
                    "SELECT bool_or(NOT pg_try_advisory_xact_lock(hashtextextended(k, 903717))) "
                    "FROM unnest(CAST(:keys AS text[])) AS t(k)"
                ),
                {"keys": keys},
            )
        )
