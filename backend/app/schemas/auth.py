"""认证相关 Schema。"""

from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints

Username = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=64)]


class LoginRequest(BaseModel):
    """登录请求（用户名和密码）。"""

    username: Username
    password: str = Field(max_length=128)


class RegisterRequest(BaseModel):
    username: Username
    password: str = Field(min_length=8, max_length=128)


class TokenResponse(BaseModel):
    """登录/刷新成功返回的令牌对。"""

    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class RefreshRequest(BaseModel):
    """刷新令牌请求。"""

    refresh_token: str


class LogoutRequest(BaseModel):
    """登出请求。"""

    refresh_token: str | None = None


class ChangePasswordRequest(BaseModel):
    """修改本人密码请求。成功后所有设备需重新登录。"""

    old_password: str
    new_password: str = Field(min_length=8, max_length=128, description="新密码, 至少 8 位")


class UserInfoResponse(BaseModel):
    """当前登录用户信息。"""

    id: UUID
    nickname: str
    username: str
