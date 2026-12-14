"""刷新令牌服务: 生命周期按 UTC 时间计算。"""

import logging
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import create_access_token, create_refresh_token, hash_refresh_token
from app.models.refresh_token import RefreshToken
from app.models.user import User

logger = logging.getLogger(__name__)


async def issue_token_pair(
    db: AsyncSession,
    user_id: UUID,
    user_agent: str | None = None,
    family_id: str | None = None,
) -> tuple[str, str]:
    """创建一对新的 access_token + refresh_token。

    Args:
        db: 数据库会话
        user_id: 用户 ID
        user_agent: 客户端 UA (可选)
        family_id: 令牌族 ID; 为 None 时自动生成新族

    Returns:
        (access_token, refresh_token_raw)
    """
    settings = get_settings()

    access_token = create_access_token(
        data={"sub": str(user_id)},
        expires_delta=timedelta(minutes=settings.access_token_expire_minutes),
    )

    raw_token, token_hash = create_refresh_token()
    if family_id is None:
        family_id = secrets.token_urlsafe(24)

    record = RefreshToken(
        user_id=user_id,
        token_hash=token_hash,
        expires_at=datetime.now(UTC) + timedelta(days=settings.refresh_token_expire_days),
        family_id=family_id,
        user_agent=user_agent,
    )
    db.add(record)

    return access_token, raw_token


async def rotate_refresh_token(
    db: AsyncSession,
    raw_token: str,
    user_agent: str | None = None,
) -> tuple[str, str] | None:
    """轮换刷新令牌: 撤销旧令牌, 签发新令牌对。

    Returns:
        (access_token, new_refresh_token_raw) on success, None on failure.

    Security:
        如果提交的令牌已被撤销 (复用检测), 整个令牌族被级联撤销并返回 None。
    """
    token_hash = hash_refresh_token(raw_token)

    result = await db.execute(
        select(RefreshToken)
        .where(RefreshToken.token_hash == token_hash)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    record = result.scalar_one_or_none()

    if record is None:
        return None

    # 复用检测: 令牌已被轮换/撤销
    if record.revoked_at is not None:
        logger.warning("检测到刷新令牌复用, 级联撤销家族 %s", record.family_id)
        await _revoke_family(db, record.family_id)
        return None

    # 过期检查
    if record.expires_at <= datetime.now(UTC):
        return None

    # 1. 撤销旧令牌
    record.revoked_at = datetime.now(UTC)

    # 2. 在同一族中签发新令牌对
    access_token, new_raw = await issue_token_pair(
        db,
        user_id=record.user_id,
        user_agent=user_agent,
        family_id=record.family_id,
    )

    return access_token, new_raw


async def revoke_token(db: AsyncSession, raw_token: str, user_id: UUID) -> bool:
    """撤销单个刷新令牌。返回是否成功找到并撤销。"""
    token_hash = hash_refresh_token(raw_token)
    result = await db.execute(
        select(RefreshToken).where(
            RefreshToken.token_hash == token_hash,
            RefreshToken.user_id == user_id,
            RefreshToken.revoked_at.is_(None),
        )
    )
    record = result.scalar_one_or_none()
    if record is None:
        return False
    record.revoked_at = datetime.now(UTC)
    return True


async def revoke_all_user_tokens(db: AsyncSession, user_id: UUID) -> int:
    """与刷新和其他设备登录串行，锁持有到新令牌签发完成。"""
    await db.execute(select(User.id).where(User.id == user_id).with_for_update())
    current = datetime.now(UTC)
    result = await db.execute(
        update(RefreshToken)
        .where(
            RefreshToken.user_id == user_id,
            RefreshToken.revoked_at.is_(None),
        )
        .values(revoked_at=current)
    )
    return result.rowcount


async def _revoke_family(db: AsyncSession, family_id: str) -> int:
    """撤销整个令牌族 (检测到令牌复用时调用)。"""
    current = datetime.now(UTC)
    result = await db.execute(
        update(RefreshToken)
        .where(
            RefreshToken.family_id == family_id,
            RefreshToken.revoked_at.is_(None),
        )
        .values(revoked_at=current)
    )
    return result.rowcount


async def cleanup_expired_tokens(db: AsyncSession) -> int:
    """清理已过期且已撤销的旧令牌记录 (定期维护)。"""
    cutoff = datetime.now(UTC) - timedelta(days=7)
    result = await db.execute(
        delete(RefreshToken).where(
            RefreshToken.expires_at < cutoff,
            RefreshToken.revoked_at.is_not(None),
        )
    )
    return result.rowcount
