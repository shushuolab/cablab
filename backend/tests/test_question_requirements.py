"""出题要求 (question_requirements) 纯函数测试: normalize / 渲染块 / 出题模板 parity。

无 DB fixture (房规: 纯单元测试独立成无 fixture 文件, 避免 asyncpg 事件循环污染)。
"""

from app.prompts.question_prompts import QUESTION_GENERATION_SYSTEM_PROMPT
from app.services.question_requirements import (
    QUESTION_REQS_MAX,
    normalize_question_requirements,
    render_requirements_block,
)


def test_normalize_rejects_garbage_shapes():
    assert normalize_question_requirements(None) == []
    assert normalize_question_requirements("多出计算题") == []  # 非 list
    assert normalize_question_requirements({"req": 1}) == []
    assert normalize_question_requirements([]) == []


def test_normalize_cleans_dedups_and_caps():
    raw = ["  多出计算题  ", "多出计算题", 42, None, "", "   ", "题干用零售场景"]
    # 压缩空白 -> 去重; 非字符串/空白项丢弃
    assert normalize_question_requirements(raw) == ["多出计算题", "题干用零售场景"]

    long_item = "要" * 250
    out = normalize_question_requirements([long_item])
    assert len(out) == 1
    assert len(out[0]) == 100  # 单条截断 100 字

    many = [f"要求{i}" for i in range(QUESTION_REQS_MAX + 3)]
    assert len(normalize_question_requirements(many)) == QUESTION_REQS_MAX


def test_render_block_empty_safe():
    assert render_requirements_block([]) == ""
    assert render_requirements_block(["  ", 42]) == ""  # normalize 后为空同样渲染空串


def test_render_block_directive_and_tagged():
    block = render_requirements_block(["多出计算题", "题干用零售场景"])
    assert block.startswith("\n")
    assert block.endswith("\n")  # 自带首尾换行, 占位符独立成行
    assert "<question_requirements>" in block
    assert "</question_requirements>" in block
    assert "- 多出计算题" in block
    assert "- 题干用零售场景" in block
    # 指令性语气 (吸取参考链接块委婉语气的教训): 明确要求逐条遵守
    assert "Honor EVERY item" in block


_PROMPT_KWARGS = {
    "domain": "围棋",
    "depth_context": "fundamental",
    "kp_title": "气与提子",
    "kp_description": "气的概念",
    "chapter_title": "第1章",
    "core_concepts": "气",
    "key_terms": "提子",
    "common_misconceptions": "斜角相邻",
    "difficulty_progression": "Gradual increase",
    "depth_requirements": "Match the outline depth",
    "mastery_tag": "learning",
    "answer_count": 0,
    "recent_performance": "从未答过",
    "difficulty_hint": "Easy to moderate.",
    "recent_questions": "该知识点暂无历史题目。",
    "already_asked_today": "",
    "kp_snapshot": "",
    "learning_preferences": "",
    "reference_links": "",
}


def test_question_prompt_empty_requirements_byte_parity():
    """空渲染逐字节中性: 空串占位与移除占位符后的模板渲染结果完全一致。"""
    without = QUESTION_GENERATION_SYSTEM_PROMPT.replace("{question_requirements}", "").format(**_PROMPT_KWARGS)
    with_empty = QUESTION_GENERATION_SYSTEM_PROMPT.format(**_PROMPT_KWARGS, question_requirements="")
    assert with_empty == without


def test_question_prompt_carries_block():
    block = render_requirements_block(["多出计算题"])
    prompt = QUESTION_GENERATION_SYSTEM_PROMPT.format(**_PROMPT_KWARGS, question_requirements=block)
    assert "<question_requirements>" in prompt
    assert "- 多出计算题" in prompt


def test_question_prompt_empty_already_asked_byte_parity():
    """同日去重块空渲染逐字节中性: 无今日作答时 prompt 与未引入该块完全一致。"""
    # _PROMPT_KWARGS 已含 already_asked_today="" (空渲染); question_requirements 按本文件惯例单独传
    without = QUESTION_GENERATION_SYSTEM_PROMPT.replace("{already_asked_today}", "").format(
        **_PROMPT_KWARGS, question_requirements=""
    )
    with_empty = QUESTION_GENERATION_SYSTEM_PROMPT.format(**_PROMPT_KWARGS, question_requirements="")
    assert with_empty == without


def test_question_prompt_carries_already_asked_block():
    from app.services.question_generator import render_already_asked_today_block

    block = render_already_asked_today_block(["下列关于 X 的说法正确的是?"])
    kwargs = {**_PROMPT_KWARGS, "already_asked_today": block, "question_requirements": ""}
    prompt = QUESTION_GENERATION_SYSTEM_PROMPT.format(**kwargs)
    assert "<already_asked_today>" in prompt
    assert "下列关于 X 的说法正确的是?" in prompt
