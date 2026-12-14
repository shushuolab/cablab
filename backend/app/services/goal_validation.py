"""学习目标有效性校验；模型调用失败时放行。"""

import logging
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.prompts.outline_prompts import GOAL_VALIDATION_SYSTEM_PROMPT
from app.schemas.ai_response import GoalValidationAIResponse
from app.services.ai_call import resolve_and_call_ai_json

logger = logging.getLogger(__name__)


_USER_MSG_TEMPLATE = "请判断下面的学习目标是否有效：\n<user_input>{domain}</user_input>"

_FALLBACK_REASON = "这还不像一个学习目标，换个说法再试试吧。"


# ---------------------------------------------------------------------------
# 异常
# ---------------------------------------------------------------------------


class GoalInvalidError(Exception):
    """学习目标未通过 AI 有效性校验."""

    def __init__(self, reason: str, suggestion: str):
        self.reason = reason
        self.suggestion = suggestion
        super().__init__(f"学习目标无效: {reason}")


# ---------------------------------------------------------------------------
# 内部实现
# ---------------------------------------------------------------------------


async def _validate_goal(db: AsyncSession, user_id: UUID, domain: str) -> GoalValidationAIResponse | None:
    """调用 AI 校验学习目标(功能点: goal_validation). 任何异常均放行(返回 None)."""
    try:
        return await resolve_and_call_ai_json(
            db=db,
            user_id=user_id,
            function_point="goal_validation",
            messages=[
                {"role": "system", "content": GOAL_VALIDATION_SYSTEM_PROMPT},
                {"role": "user", "content": _USER_MSG_TEMPLATE.format(domain=domain)},
            ],
            schema=GoalValidationAIResponse,
            temperature=0.1,
            max_tokens=300,
        )
    except Exception:
        logger.exception("学习目标校验调用失败, 放行请求: domain=%s", domain)
        return None


# ---------------------------------------------------------------------------
# 对外入口
# ---------------------------------------------------------------------------


async def guard_goal_creation(db: AsyncSession, user_id: UUID, domain: str) -> None:
    """校验学习目标有效性，不限制创建频率。"""
    result = await _validate_goal(db, user_id, domain)
    if result is not None and not result.valid:
        logger.info("学习目标未通过校验: user=%s, domain=%s, reason=%s", user_id, domain, result.reason)
        raise GoalInvalidError(result.reason or _FALLBACK_REASON, result.suggestion)
