"""创建用户名密码账号。用户名唯一性由数据库在同一事务内裁决。"""

from fastapi import HTTPException
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import get_password_hash
from app.models.user import User


async def create_account(db: AsyncSession, username: str, password: str, *, nickname: str | None = None) -> User:
    user = await db.scalar(
        insert(User)
        .values(
            username=username,
            nickname=nickname or username,
            password_hash=get_password_hash(password),
        )
        .on_conflict_do_nothing(index_elements=[User.username])
        .returning(User)
    )
    if user is None:
        raise HTTPException(409, "用户名已被使用")
    return user
