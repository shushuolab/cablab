"""知识卡片纯单元测试 (无 fixture, 不碰 DB)。

覆盖: AI 输出 schema 护栏 / normalize_card 规范化 / question_context 渲染 /
生成 prompt 占位符完整性。
"""

import uuid

import pytest
from app.models.knowledge_card import CardChatMessage
from app.prompts.knowledge_card_prompts import KNOWLEDGE_CARD_GENERATION_PROMPT
from app.schemas.ai_response import CardSectionAI, KnowledgeCardAIResponse
from app.services import card_chat
from app.services.knowledge_card import normalize_card, render_question_context
from pydantic import ValidationError


def _valid(**over) -> KnowledgeCardAIResponse:
    base = dict(
        one_liner="一句话定义",
        key_terms=["术语一", "术语二"],
        sections=[
            CardSectionAI(heading="是什么", body_markdown="正文一"),
            CardSectionAI(heading="为什么重要", body_markdown="正文二"),
            CardSectionAI(heading="核心思路", body_markdown="正文三"),
        ],
    )
    base.update(over)
    return KnowledgeCardAIResponse(**base)


# --- schema 护栏 ---


def test_sections_count_bounds():
    with pytest.raises(ValidationError):
        _valid(sections=_valid().sections[:2])
    with pytest.raises(ValidationError):
        _valid(sections=_valid().sections * 3)  # 9 节


def test_heading_and_body_length_bounds():
    heading = "底层原理：Futex 快速路径与 Top-Down 性能分析"
    card = _valid(sections=[CardSectionAI(heading=heading, body_markdown="b"), *_valid().sections])
    assert normalize_card(card)["sections"][0]["heading"] == heading
    with pytest.raises(ValidationError):
        CardSectionAI(heading="", body_markdown="b")
    with pytest.raises(ValidationError):
        _valid(sections=[CardSectionAI(heading="h", body_markdown="b" * 601), *_valid().sections])


def test_key_terms_bound():
    with pytest.raises(ValidationError):
        _valid(key_terms=[f"t{i}" for i in range(7)])


def test_one_liner_bound():
    with pytest.raises(ValidationError):
        _valid(one_liner="x" * 81)


# --- normalize_card ---


def test_normalize_strips_and_drops_empty_sections():
    # 空白串可过 schema (min_length=1), 由 normalize 兜底丢弃/strip
    data = _valid(
        one_liner="  一句话  ",
        key_terms=["  术语  ", "", "术语"],
        sections=[
            CardSectionAI(heading=" 是什么 ", body_markdown=" 正文\n"),
            CardSectionAI(heading="   ", body_markdown="空标题丢弃"),
            CardSectionAI(heading="空正文", body_markdown="   "),
            CardSectionAI(heading="二", body_markdown="b2"),
            CardSectionAI(heading="三", body_markdown="b3"),
        ],
    )
    card = normalize_card(data)
    assert card["version"] == 1
    assert card["one_liner"] == "一句话"
    assert card["key_terms"] == ["术语"]
    assert [s["heading"] for s in card["sections"]] == ["是什么", "二", "三"]
    assert card["sections"][0]["body_markdown"] == "正文"


def test_normalize_does_not_truncate():
    # 超限输入绕过 schema 直测 normalize: 任何字段都不截断 — 长度边界由
    # schema 硬校验 + Agent completion_check 驳回保证, 截断只会切烂英文长术语
    long_term = "ActiveProcessorCount" * 3
    data = KnowledgeCardAIResponse.model_construct(
        one_liner="x" * 100,
        key_terms=[long_term, "  短术语  ", long_term],
        sections=[CardSectionAI.model_construct(heading=f"h{i}" * 20, body_markdown="b" * 1000) for i in range(6)],
    )
    card = normalize_card(data)
    assert card["one_liner"] == "x" * 100
    # 长术语原样保留 (strip 生效, 去重生效, 无截断)
    assert card["key_terms"] == [long_term, "短术语"]
    assert card["sections"][0]["heading"] == "h0" * 20
    assert len(card["sections"][0]["body_markdown"]) == 1000


def test_normalize_rejects_too_few_sections_after_drop():
    data = _valid(
        sections=[
            CardSectionAI(heading="一", body_markdown="b"),
            CardSectionAI(heading="  ", body_markdown="丢"),
            CardSectionAI(heading="三", body_markdown="   "),
        ]
    )
    with pytest.raises(ValueError):
        normalize_card(data)


# --- question_context 渲染 ---


def test_render_question_context_empty():
    assert render_question_context(None) == "(none)"
    assert render_question_context({}) == "(none)"
    assert render_question_context({"core_concepts": []}) == "(none)"


def test_render_question_context_lines():
    text = render_question_context({"core_concepts": ["a", "b"], "key_terms": [], "common_misconceptions": ["m"]})
    assert text.splitlines() == ["Core concepts: a; b", "Common misconceptions: m"]


# --- prompt 占位符 ---


def test_generation_prompt_placeholders_complete():
    rendered = KNOWLEDGE_CARD_GENERATION_PROMPT.format(
        kp_title="t",
        kp_description="d",
        chapter_title="c",
        domain="dom",
        depth_context="dc",
        question_context="qc",
        learning_preferences="lp",
        reference_links="rl",
    )
    assert "{kp_title}" not in rendered
    assert "set_card_overview" in rendered and "add_steps" in rendered
    # Web research 节与链接规则 (Agent 路径: 工具可用, 禁止凭记忆写 URL)
    assert "# Web research" in rendered
    assert "ZERO tool calls" in rendered
    assert "NEVER write a URL from memory" in rendered


# --- 墓碑/watermark 纯函数 (自 test_card_chat_api 归位: 同步测试不进 DB 文件) ---


def _msg(seq: int, role: str = "user", content: str = "x") -> CardChatMessage:
    return CardChatMessage(id=uuid.uuid4(), conversation_id=uuid.uuid4(), seq=seq, role=role, content=content)


def test_select_visible_messages():
    msgs = [_msg(1), _msg(2), _msg(3)]
    assert [m.seq for m in card_chat.select_visible_messages(msgs, 2)] == [3]
    assert [m.seq for m in card_chat.select_visible_messages(msgs, 0)] == [1, 2, 3]


def test_digest_material_watermark_and_caps():
    msgs = [_msg(i, content=f"m{i}" * 5) for i in range(1, 6)]
    text, upto, truncated = card_chat.build_digest_material(msgs, 2)
    assert "用户: m3m3m3m3m3" in text
    assert "m2m2" not in text
    assert upto == 5 and truncated is False

    big = [_msg(i, role="ai", content="x" * 9000) for i in range(1, 5)]
    text, upto, truncated = card_chat.build_digest_material(big, 0, max_chars=2500)
    assert upto == 2  # 单条截断 1000 字后, 第三条超总 cap 留下轮
    assert truncated is True

    assert card_chat.build_digest_material(msgs, 5) == ("", 5, False)


def test_deletable_seq_bound():
    assert card_chat.deletable_seq_bound(0, 5) == 0
    assert card_chat.deletable_seq_bound(7, 0) == 0
    assert card_chat.deletable_seq_bound(7, 5) == 5
    assert card_chat.deletable_seq_bound(3, 9) == 3
