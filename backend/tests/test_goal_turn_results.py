"""Claims are checked against successful writes, while questions remain ordinary chat."""

import pytest
from app.services.goal_turn_results import GoalTurnResults, clean_goal_reply


@pytest.mark.parametrize(
    ("message", "reply", "tool"),
    [
        ("每天15分钟，请设置好", "都记下了。", "set_daily_minutes"),
        ("删除原偏好，以后多举例", "已保存你的偏好。", "save_learning_preferences"),
        ("移除第一章知识点", "已移除该知识点。", "delete_knowledge_points"),
        ("把知识点移到第三章", "已移动到第三章。", "save_knowledge_point"),
    ],
)
def test_action_claim_requires_successful_tool(message, reply, tool):
    results = GoalTurnResults(message, editing=True)
    assert results.deficiencies(reply)
    results.observe(tool, {"chapter_index": 3}, "NOT_FOUND: 无法修改")
    assert results.deficiencies(reply)
    results.observe(tool, {"chapter_index": 3}, '{"status":"staged"}')
    assert not results.deficiencies(reply)


def test_move_requires_position_and_normal_discussion_does_not_write():
    results = GoalTurnResults("移动到第三章", editing=True)
    results.observe("save_knowledge_point", {"title": "新名称"}, "{}")
    assert results.deficiencies("已移动到第三章。")
    assert not results.deficiencies("想放在该章的哪个位置？")
    assert not GoalTurnResults("去掉某知识点", editing=True).deficiencies("可以，继续说说你的想法。")


def test_count_confirmation_and_copy():
    results = GoalTurnResults("首次安排1题", awaiting_count=True)
    assert results.deficiencies("已安排首次1题，已显示确认卡。")
    results.observe("set_initial_question_count", {"count": 1}, "已设置")
    assert not results.deficiencies("已安排首次1题，已显示确认卡。")
    assert clean_goal_reply("**「手冲」**：knowledge_first") == "「手冲」：先学后练"


def test_recommendation_does_not_claim_generation_started():
    result = GoalTurnResults("请推荐深度", depth_selected=False)
    assert result.deficiencies("章节大纲正在后台生成，请稍候。")
    assert not result.deficiencies("推荐日常应用，请点击卡片选择。")


def test_collective_success_and_numbered_list_cannot_hide_missing_writes():
    request_text = "把甲改名为乙；恢复丙，展示保存卡"
    result = GoalTurnResults(request_text, editing=True)
    assert result.deficiencies("两处都处理好了。1. 改名：甲变成乙。2. 恢复：丙回到第一章。")
    result.observe("save_learning_preferences", {}, "{}")
    assert result.deficiencies("两处都处理好了。1. 改名：甲变成乙。2. 恢复：丙回到第一章。")


def test_plain_reply_and_legacy_wrapper_are_both_supported():
    from app.services.guided_outline_agent import _parse_chat_response

    assert _parse_chat_response("普通中文回复，公式包含 {a,b}。 ").response == "普通中文回复，公式包含 {a,b}。"
    assert _parse_chat_response('{"response":"旧格式回复"}').response == "旧格式回复"
    with pytest.raises(ValueError):
        _parse_chat_response("")
