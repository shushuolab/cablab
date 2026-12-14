"""安全与认证工具函数。

提供密码哈希(bcrypt)、JWT 编码/解码、以及刷新令牌生成/哈希。
"""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from jose import jwt
from passlib.context import CryptContext

from app.core.config import get_settings

settings = get_settings()

pwd_context = CryptContext(
    schemes=["pbkdf2_sha256", "bcrypt_sha256", "bcrypt"], pbkdf2_sha256__default_rounds=600000, deprecated="auto"
)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """验证明文密码是否与哈希匹配。"""
    return pwd_context.verify(plain_password, hashed_password)


def get_password_hash(password: str) -> str:
    """生成密码哈希。"""
    return pwd_context.hash(password)


def create_access_token(data: dict, expires_delta: timedelta | None = None) -> str:
    """生成 JWT access token。"""
    to_encode = data.copy()
    # JWT 有效期按当前 UTC 时间计算。
    expire = datetime.now(UTC) + (
        expires_delta if expires_delta else timedelta(minutes=settings.access_token_expire_minutes)
    )
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(to_encode, settings.secret_key, algorithm=settings.algorithm)
    return encoded_jwt


def decode_access_token(token: str) -> dict:
    """解码并验证 JWT token。

    验证失败时抛出 JWTError。
    """
    payload = jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])
    return payload


def create_refresh_token() -> tuple[str, str]:
    """生成一个刷新令牌。

    Returns:
        (raw_token, token_hash) -- raw_token 发送给客户端, token_hash 存入数据库。
    """
    raw_token = secrets.token_urlsafe(48)
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
    return raw_token, token_hash


def hash_refresh_token(raw_token: str) -> str:
    """计算刷新令牌的 SHA-256 哈希。"""
    return hashlib.sha256(raw_token.encode()).hexdigest()
