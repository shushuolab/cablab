"""到期状态只描述日期, 不把逾期当成已经遗忘。"""

from datetime import timedelta

from app.core.clock import now
from app.services.review_pool import schedule_bucket


def test_future_review_is_not_due():
    assert schedule_bucket(now() + timedelta(days=2)) == ("solid", 0)


def test_today_is_due_without_debt():
    assert schedule_bucket(now()) == ("due", 0)


def test_overdue_days_are_calendar_days():
    assert schedule_bucket(now() - timedelta(days=3)) == ("fading", 3)
