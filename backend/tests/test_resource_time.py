"""Content dates come from the upstream payload, independently of feed publication."""

from datetime import UTC, datetime

import pytest
from app.services.resources import content_time


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        ({"create_time": 1735689600, "edit_time": 1767225600}, datetime(2025, 1, 1, tzinfo=UTC)),
        ({"edit_time": 1767225600}, datetime(2026, 1, 1, tzinfo=UTC)),
        ({"create_time": 0, "edit_time": 1767225600}, datetime(2026, 1, 1, tzinfo=UTC)),
        ({"create_time": 10**40, "edit_time": 1767225600}, datetime(2026, 1, 1, tzinfo=UTC)),
        (None, None),
        ({}, None),
        ({"published_text": "5天前"}, None),
        ({"create_time": None, "edit_time": 0}, None),
        ({"create_time": True, "edit_time": -1}, None),
        ({"create_time": "2026-01-01", "edit_time": 10**40}, None),
    ],
)
def test_source_content_time(metadata, expected):
    assert content_time(metadata) == expected
