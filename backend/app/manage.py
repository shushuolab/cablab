"""在实例主机上管理账号。密码通过终端安全输入。"""

import argparse
import asyncio
from getpass import getpass

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select

from app.core.database import async_session_factory, engine
from app.core.security import get_password_hash
from app.models.user import User
from app.schemas.auth import RegisterRequest
from app.services.accounts import create_account
from app.services.token_service import revoke_all_user_tokens


async def manage(command: str, username: str) -> None:
    password = getpass("密码: ")
    if password != getpass("确认密码: "):
        raise SystemExit("两次输入的密码不一致")
    try:
        data = RegisterRequest(username=username, password=password)
    except ValidationError:
        raise SystemExit("用户名需为 2 至 64 个字符，密码需为 8 至 128 个字符") from None
    try:
        async with async_session_factory.begin() as db:
            if command == "create-user":
                await create_account(db, data.username, data.password)
            else:
                user = await db.scalar(select(User).where(User.username == data.username).with_for_update())
                if user is None:
                    raise SystemExit("账号不存在")
                user.password_hash = get_password_hash(data.password)
                await revoke_all_user_tokens(db, user.id)
    except HTTPException as error:
        raise SystemExit(error.detail) from None
    finally:
        await engine.dispose()
    print("账号已更新")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["create-user", "reset-password"])
    parser.add_argument("username")
    args = parser.parse_args()
    asyncio.run(manage(args.command, args.username))
