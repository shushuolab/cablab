"""本课偏好快照：文稿与导演共用，不随目标编辑、逐幕上下文或续跑变化。"""

from copy import deepcopy
from typing import TypedDict, cast

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.easy_lesson import EasyLesson
from app.services.learning_preferences import (
    _PREF_BLOCK_CHARS,
    _PREF_BLOCK_MULTI_CHARS,
    _lesson_style_guidance,
    load_preference_data,
    render_preference_text,
    wrap_preference_text,
)


class LessonPreferenceSnapshot(TypedDict):
    version: int
    requirements: str
    learning_preferences: str
    script_style_guidance: str


async def freeze_lesson_preferences(
    db: AsyncSession, lesson: EasyLesson, requirements: str
) -> LessonPreferenceSnapshot:
    """首次写作前读取并持久化；调用方在首次AI调用前提交，重试复用已有快照。"""
    draft = dict(lesson.visual_draft or {})
    if "preferences" not in draft:
        prefs, entries = await load_preference_data(db, lesson.user_id, lesson.effective_kp_ids)
        requirements = requirements.strip()
        budget = _PREF_BLOCK_CHARS if len(lesson.effective_kp_ids) == 1 else _PREF_BLOCK_MULTI_CHARS
        draft["preferences"] = {
            "version": 1,
            "requirements": requirements,
            "learning_preferences": render_preference_text(prefs, entries, budget),
            "script_style_guidance": _lesson_style_guidance(prefs, entries) if entries and not requirements else "",
        }
        lesson.visual_draft = draft
        await db.flush()
    return cast("LessonPreferenceSnapshot", deepcopy(draft["preferences"]))


def script_preference_block(snapshot: LessonPreferenceSnapshot) -> str:
    """写作策略与用户偏好分开保存；默认写作策略不进入导演上下文。"""
    block = wrap_preference_text(snapshot["learning_preferences"])
    if block:
        block += (
            "For conflicting presentation preferences, this lesson's custom requirements take precedence, "
            "then the relevant knowledge-point wishes, then goal-level style preferences. "
            "Keep source and factual constraints intact.\n"
        )
    return block + snapshot["script_style_guidance"]
