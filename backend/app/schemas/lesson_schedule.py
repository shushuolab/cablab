"""每日预约设置。"""

import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator

from app.schemas.lesson_visual import PresentationMode


class LessonScheduleRequest(BaseModel):
    local_time: str
    timezone: str = Field(max_length=64)
    duration_minutes: int = 5
    requirements: str = Field(default="", max_length=100)
    presentation_mode: PresentationMode = "audio"
    enabled: bool = True

    @field_validator("local_time")
    @classmethod
    def valid_time(cls, value: str) -> str:
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
            raise ValueError("请选择有效时间")
        return value

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("时区无效") from exc
        return value
