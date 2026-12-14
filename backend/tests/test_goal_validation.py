"""Goal validity checks retain error behavior without throttling repeated requests."""

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from app.schemas.ai_response import GoalValidationAIResponse
from app.services import goal_validation
from app.services.goal_validation import GoalInvalidError


@pytest.mark.asyncio
async def test_many_goal_validations_are_allowed(monkeypatch):
    validator = AsyncMock(return_value=GoalValidationAIResponse(valid=True))
    monkeypatch.setattr(goal_validation, "_validate_goal", validator)
    user_id = uuid4()
    for _ in range(25):
        await goal_validation.guard_goal_creation(None, user_id, "Python 编程")
    assert validator.await_count == 25


@pytest.mark.asyncio
async def test_invalid_result_raises_with_fields(monkeypatch):
    validator = AsyncMock(
        return_value=GoalValidationAIResponse(
            valid=False, reason="这看起来不像一个学习目标", suggestion="试试输入一个具体的学科或技能"
        )
    )
    monkeypatch.setattr(goal_validation, "_validate_goal", validator)
    with pytest.raises(GoalInvalidError) as exc_info:
        await goal_validation.guard_goal_creation(None, uuid4(), "你好呀")
    assert exc_info.value.reason == "这看起来不像一个学习目标"
    assert exc_info.value.suggestion == "试试输入一个具体的学科或技能"


@pytest.mark.asyncio
async def test_validate_goal_fails_open_on_ai_error(monkeypatch):
    monkeypatch.setattr(goal_validation, "resolve_and_call_ai_json", AsyncMock(side_effect=RuntimeError("AI down")))
    assert await goal_validation._validate_goal(None, uuid4(), "任何内容") is None
