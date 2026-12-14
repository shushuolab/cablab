"""社区实例的密码账号与会话。"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.database import get_db
from app.core.security import get_password_hash, hash_refresh_token, verify_password
from app.models.refresh_token import RefreshToken
from app.models.user import User
from app.schemas.auth import (
    ChangePasswordRequest,
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    RegisterRequest,
    TokenResponse,
    UserInfoResponse,
)
from app.services import account_service
from app.services.accounts import create_account
from app.services.token_service import (
    issue_token_pair,
    revoke_all_user_tokens,
    revoke_token,
    rotate_refresh_token,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["auth"])


@router.post("/auth/login", response_model=TokenResponse)
async def login(
    payload: LoginRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    request: Request,
) -> TokenResponse:
    """用户登录, 校验用户名 + 密码后返回 JWT token 对。"""
    result = await db.execute(select(User).where(User.username == payload.username.strip()).with_for_update())
    user = result.scalar_one_or_none()

    if user is None or user.password_hash is None or not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户名或密码错误",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if user.is_banned:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="账号已被封禁")

    user_agent = request.headers.get("user-agent", "")[:512]
    access_token, refresh_token = await issue_token_pair(db, user.id, user_agent)
    return TokenResponse(access_token=access_token, refresh_token=refresh_token)


@router.get("/auth/options")
async def auth_options() -> dict[str, bool]:
    return {"registration_enabled": get_settings().registration_enabled}


@router.post("/auth/register", response_model=TokenResponse, status_code=201)
async def register(
    payload: RegisterRequest, db: Annotated[AsyncSession, Depends(get_db)], request: Request
) -> TokenResponse:
    if not get_settings().registration_enabled:
        raise HTTPException(403, "此实例由管理员创建账号")
    user = await create_account(db, payload.username, payload.password)
    access, refresh = await issue_token_pair(db, user.id, request.headers.get("user-agent", "")[:512])
    return TokenResponse(access_token=access, refresh_token=refresh)


@router.get("/auth/me", response_model=UserInfoResponse)
async def get_me(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> UserInfoResponse:
    return UserInfoResponse(
        id=user.id,
        nickname=user.nickname,
        username=user.username,
    )


@router.post("/auth/refresh", response_model=TokenResponse)
async def refresh(
    payload: RefreshRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    request: Request,
) -> TokenResponse:
    """使用刷新令牌获取新的令牌对 (令牌轮换)。已封禁用户拒绝刷新。"""
    # 封禁检查: 由刷新令牌记录定位用户 (轮换前拦截)
    token_hash = hash_refresh_token(payload.refresh_token)
    token_user = await db.scalar(
        select(User)
        .join(RefreshToken, RefreshToken.user_id == User.id)
        .where(RefreshToken.token_hash == token_hash)
        .with_for_update(of=User)
    )
    if token_user is None:
        raise HTTPException(status_code=401, detail="刷新令牌无效或已过期", headers={"WWW-Authenticate": "Bearer"})
    if token_user.is_banned:
        raise HTTPException(status_code=403, detail="账号已被封禁")

    user_agent = request.headers.get("user-agent", "")[:512]
    result = await rotate_refresh_token(db, payload.refresh_token, user_agent)

    # 成功轮换和复用撤销都必须先持久化，再返回对应的 HTTP 状态。
    await db.commit()
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="刷新令牌无效或已过期",
            headers={"WWW-Authenticate": "Bearer"},
        )

    access_token, new_refresh_token = result
    return TokenResponse(access_token=access_token, refresh_token=new_refresh_token)


@router.post("/auth/logout")
async def logout(
    payload: LogoutRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    """登出: 撤销指定的或用户所有的刷新令牌。"""
    if payload.refresh_token:
        await revoke_token(db, payload.refresh_token, user.id)
    else:
        await revoke_all_user_tokens(db, user.id)
    return {"detail": "已登出"}


@router.post("/auth/change-password")
async def change_password(
    payload: ChangePasswordRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    """修改本人密码: 校验原密码, 成功后撤销全部刷新令牌 (所有设备需重新登录)。"""
    if user.password_hash is None:
        raise HTTPException(status_code=400, detail="该账号未设置密码，请联系管理员重置")
    if not verify_password(payload.old_password, user.password_hash):
        raise HTTPException(status_code=401, detail="原密码错误")

    user.password_hash = get_password_hash(payload.new_password)
    await db.flush()
    revoked = await revoke_all_user_tokens(db, user.id)
    await db.commit()
    logger.info("用户 %s 修改密码, 已撤销 %d 个刷新令牌", user.username, revoked)
    return {"detail": "密码已修改，请重新登录"}


@router.post("/auth/delete-account")
async def delete_account(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    """注销账号: 级联删除用户及其全部关联数据, 不可恢复。"""
    from app.models.outline import Outline
    from app.services.cancel_generation import stop_outline_work

    outlines = list(await db.scalars(select(Outline.id).where(Outline.user_id == user.id)))
    await db.commit()
    for outline_id in outlines:
        await stop_outline_work(user.id, outline_id)
    await account_service.delete_account(db, user)
    await db.commit()
    return {"message": "账号已注销"}
