"""agent_activity 注册表纯单元测试 (进程内内存态, 无 DB / 无 fixture 依赖)。"""

from app.services import agent_activity
from app.services.agent_activity import (
    clear_activity,
    get_activity,
    make_activity_key,
    mark_tool_end,
    mark_tool_start,
)


def setup_function():
    agent_activity._activity.clear()


def test_key_format():
    assert make_activity_key("guided", "abc") == "guided:abc"


def test_mark_and_get():
    key = make_activity_key("guided", "d1")
    assert get_activity(key) is None
    mark_tool_start(key, "web_search")
    assert get_activity(key) == "web_search"
    mark_tool_end(key, "web_search")
    assert get_activity(key) is None


def test_untracked_tools_ignored():
    key = make_activity_key("dispute", "x")
    mark_tool_start(key, "get_answer_history")
    assert get_activity(key) is None
    mark_tool_end(key, "get_answer_history")  # 不抛
    assert get_activity(key) is None


def test_overwrite_latest_wins_and_end_is_scoped():
    key = make_activity_key("guided", "d2")
    mark_tool_start(key, "web_search")
    mark_tool_start(key, "web_fetch")
    assert get_activity(key) == "web_fetch"
    # end 只清自己的条目: 不匹配的 end 不误删当前活动
    mark_tool_end(key, "web_search")
    assert get_activity(key) == "web_fetch"
    mark_tool_end(key, "web_fetch")
    assert get_activity(key) is None


def test_stale_entry_expires():
    key = make_activity_key("guided", "d3")
    mark_tool_start(key, "web_search")
    tool, ts = agent_activity._activity[key]
    agent_activity._activity[key] = (tool, ts - 121)  # 超过 120s TTL
    assert get_activity(key) is None
    assert key not in agent_activity._activity  # 读取时顺手清理


def test_fresh_entry_not_expired():
    key = make_activity_key("guided", "d4")
    mark_tool_start(key, "web_fetch")
    tool, ts = agent_activity._activity[key]
    agent_activity._activity[key] = (tool, ts - 119)
    assert get_activity(key) == "web_fetch"


def test_clear_activity_idempotent():
    key = make_activity_key("dispute", "y")
    mark_tool_start(key, "web_fetch")
    clear_activity(key)
    assert get_activity(key) is None
    clear_activity(key)  # 再清一次不抛
