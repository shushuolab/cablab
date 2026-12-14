"""预约预留时间与实际备课启动时间共用的规则。"""

from app.core.config import get_settings


def preparation_lead_minutes(duration_minutes: int = 5, presentation_mode: str = "audio") -> int:
    settings = get_settings()
    minimum = max(settings.lesson_reservation_min_ahead_minutes, settings.lesson_reservation_lead_minutes)
    # 两节并发的15分钟画着讲约需38分钟；按课时三倍留出备课余量。
    return max(minimum, duration_minutes * 3) if presentation_mode == "illustrated" else minimum
