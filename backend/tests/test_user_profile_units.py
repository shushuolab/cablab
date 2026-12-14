"""画像执行契约与有界增量批次。"""

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from app.services.user_profile import ProfileUpdate, _generate, inject_profile, pack_materials
from pydantic import ValidationError


def material(content):
    return SimpleNamespace(
        id=uuid4(),
        source="card_chat",
        source_id=str(uuid4()),
        scope="one kp",
        created_at=datetime.now(UTC),
        offset=0,
        content=content,
        context="前文",
    )


def test_contract_limits_and_evidence():
    for value in ("字" * 401, "两段\n文字"):
        with pytest.raises(ValidationError):
            ProfileUpdate(changed=True, profile_text=value, evidence_ids=["id"], reason="新信息")
    with pytest.raises(ValidationError):
        ProfileUpdate(changed=True, profile_text="偏好先举例", evidence_ids=[], reason="无依据")
    assert ProfileUpdate(changed=False, profile_text="", evidence_ids=[], reason="无信息").profile_text == ""


def test_chunks_resume_without_skipping_and_share_context_budget():
    rows = [material("abcdefgh"), material("ijk")]
    items, positions = pack_materials(rows, 5, 1)
    assert items[0]["content"] == "abcde" and items[0]["continues"]
    assert positions == [(rows[0].id, 5, 8)]
    rows[0].offset = 5
    items, positions = pack_materials(rows, 8, 1)
    assert [i["content"] for i in items] == ["fgh", "ijk"]
    assert sum(len(i["context_only"]) for i in items) == 1
    assert [p[1] for p in positions] == [8, 3]


def test_injection_empty_identity_and_no_mutation():
    original = [{"role": "system", "content": "evaluation constraints"}, {"role": "user", "content": "question"}]
    assert inject_profile(original, "") is original
    result = inject_profile(original, "\nbackground")
    assert result[0]["content"] == "evaluation constraints\nbackground"
    assert original[0]["content"] == "evaluation constraints"
    assert result[1] == original[1]


@pytest.mark.asyncio
async def test_model_contract_repair_and_real_usage():
    mid = str(uuid4())
    bad = {"changed": True, "profile_text": "字" * 401, "evidence_ids": [mid], "reason": "新增"}
    good = {**bad, "profile_text": "用户平时喜欢先看案例。"}
    create = AsyncMock(
        side_effect=[
            SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(value)))],
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            )
            for value in (bad, good)
        ]
    )
    resolved = SimpleNamespace(
        client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
        model="fake",
        temperature=0.2,
        enable_thinking=False,
    )
    result, usage = await _generate(resolved, {"old_profile": "", "materials": [{"id": mid}]})
    assert result.profile_text == good["profile_text"]
    assert usage["total_tokens"] == 30 and create.await_count == 2
