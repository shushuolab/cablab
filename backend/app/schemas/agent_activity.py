"""Agent 回合内工具活动的前端轮询响应。"""

from pydantic import BaseModel


class AgentActivityResponse(BaseModel):
    """当前正在执行的活动名 (web_search / web_fetch / ai_notes); null = 无活动在跑。

    前端把活动名映射为中文文案 (后端保持英文枚举, 惯例同其他状态字段)。
    """

    activity: str | None = None
