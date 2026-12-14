"""Control the clock inside the current pytest process."""

from datetime import UTC, datetime

_test_time: datetime | None = None


def set_test_time(value: datetime | None) -> None:
    global _test_time
    _test_time = value.astimezone(UTC) if value is not None else None


def get_test_time() -> datetime | None:
    return _test_time
