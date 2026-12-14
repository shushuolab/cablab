"""Pure debate contracts, separate from database fixtures."""

import re

import pytest
from app.prompts import debate_prompts
from app.schemas.debate import DebateSpeech, DebateStart
from pydantic import ValidationError


def test_speech_hard_limit_counts_chinese_latin_and_punctuation():
    assert len(DebateSpeech(content="条件UPDATE。" * 12).content) == 108
    with pytest.raises(ValidationError):
        DebateSpeech(content="论" * 121)
    with pytest.raises(ValidationError):
        DebateSpeech(content="UPDATE " * 18)


def test_opponent_level_rejects_unrecognized_input():
    assert DebateStart(side="pro").opponent_level == "standard"
    with pytest.raises(ValidationError):
        DebateStart(side="pro", opponent_level="genius")


def test_all_debate_instruction_templates_are_english():
    for name in [
        "COMMON",
        "PREPARE",
        "TOPIC_REVIEW",
        "SPEECH",
        "POSITION_PROMPT",
        "OPPONENT_LEVEL_PROMPT",
        "JUDGE",
        "JUDGE_FINAL",
        "RECAP",
        "SPEECH_CONTEXT",
        "OPENING_REQUEST",
        "JSON_OUTPUT_INSTRUCTION",
        "SPEECH_REVIEW",
        "SPEECH_CORRECTION",
    ]:
        assert not re.search(r"[\u4e00-\u9fff]", getattr(debate_prompts, name)), name


@pytest.mark.parametrize("legacy", [False, True])
def test_judge_budget_settings_accept_current_and_legacy_environment(monkeypatch, legacy):
    from app.core.config import Settings

    for suffix in ("ITERATIONS", "WEB_CALLS", "TIMEOUT"):
        monkeypatch.delenv(f"DEBATE_JUDGE_{suffix}", raising=False)
        monkeypatch.delenv(f"DEBATE_VERIFY_{suffix}", raising=False)
    prefix = "DEBATE_VERIFY" if legacy else "DEBATE_JUDGE"
    monkeypatch.setenv(f"{prefix}_ITERATIONS", "5")
    monkeypatch.setenv(f"{prefix}_WEB_CALLS", "2")
    monkeypatch.setenv(f"{prefix}_TIMEOUT", "45")
    settings = Settings(_env_file=None)
    assert (settings.debate_judge_iterations, settings.debate_judge_web_calls, settings.debate_judge_timeout) == (
        5,
        2,
        45,
    )
