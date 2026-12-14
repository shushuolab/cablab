"""用户设置不暴露内部记忆排期参数。"""

import pytest

from tests.test_learning_evidence_api import env as learning_env

env = learning_env
pytestmark = pytest.mark.asyncio


async def test_get_settings(env):
    _, client = env
    response = await client.get("/api/v1/settings")
    assert response.status_code == 200
    assert "desired_retention" not in response.json()
    assert "merge_outlines" not in response.json()
    assert "daily_minutes" in response.json()


async def test_set_active_outline(env):
    ids, client = env
    path = "/api/v1/settings/active-outline"
    for outline_id in (str(ids["outline"]), None):
        response = await client.put(path, json={"outline_id": outline_id})
        assert response.status_code == 200
        assert response.json()["active_outline_id"] == outline_id
        assert "merge_outlines" not in response.json()


async def test_review_frequency_is_not_user_configurable(env):
    _, client = env
    response = await client.put("/api/v1/settings/review-policy", json={"desired_retention": 0.95})
    assert response.status_code == 404


async def test_merge_outlines_setting_removed(env):
    _, client = env
    response = await client.put("/api/v1/settings/merge-outlines", json={"enabled": True})
    assert response.status_code == 404
