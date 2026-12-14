async def prepare_lesson(db, lesson, *, minutes=5, mode="audio"):
    from app.services.lesson_operations import reserve_lesson

    await reserve_lesson(db, lesson.user_id, lesson.ai_trace_key, minutes, mode, outline_id=lesson.outline_id)
