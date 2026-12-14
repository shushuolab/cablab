"""健康检查接口的响应模型。"""

from pydantic import BaseModel

from app import __version__


class HealthResponse(BaseModel):
    """健康检查响应，包含服务状态与版本信息。"""

    status: str = "ok"
    version: str = __version__
