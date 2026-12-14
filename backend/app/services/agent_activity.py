"""Agent web 工具活动注册表 (进程内内存态, 跨请求可见)。

引导创建 chat / 问一问追问的 POST 端点会阻塞到 Agent 回合结束, 前端在回合
进行中轮询对应的 agent-activity 轻量端点, 把"当前正在执行的 web 工具"渲染为
三点气泡旁的文案 (web_search -> 正在查资料 / web_fetch -> 正在分析网页内容 /
ai_notes -> 正在记录关键信息)。出题 (scope "question", key 为会话 id) 同样
登记: 生成发生在后台预生成任务或阻塞请求内, 前端加载骨架屏期间轮询
GET /sessions/{id}/agent-activity 展示真实检索状态。

设计约束:
- 单 worker 部署 (systemd uvicorn 无 --workers), 与 guided_outline_generation
  的 _guided_draft_tasks 进程内注册表同先例; 多进程部署需换共享存储。
- 只跟踪有展示价值的慢工具 (web 工具与备注记录轮; 其余毫秒级的 DB 工具不跟踪);
  AgentRunner 串行执行工具, 同一 key 任一时刻至多一个活动条目, 前端天然
  "只展示一种文案"。备注检查点轮 (run_memo_round) 在整轮期间登记 ai_notes,
  让气泡文案覆盖模型思考时间, 而非仅工具执行的毫秒级窗口。
- 条目带 monotonic 时间戳, 读取时超过 TTL 视为过期 (进程内异常路径漏清理
  的兜底); 回合结束路径 (finally) 主动清理。
- 知识卡使用独立的 card_generation / card_chat 活动域；研究阶段保持到写入开始，
  首次骨架和对话气泡互不覆盖，不向界面传递后台重试次数。
"""

import time
from uuid import UUID

_TRACKED_TOOLS = frozenset({"web_search", "web_fetch", "ai_notes", "card_planning", "card_writing", "card_editing"})
_STALE_SECONDS = 120.0

# key -> (tool_name, monotonic 时间戳)
_activity: dict[str, tuple[str, float]] = {}


def make_activity_key(scope: str, entity_id: UUID | str) -> str:
    """活动条目 key: scope 为 "guided" / "dispute" / "question", entity 为草稿/追问/会话 id。"""
    return f"{scope}:{entity_id}"


def mark_tool_start(key: str, tool_name: str) -> None:
    """工具开始执行时登记 (非跟踪工具忽略)。"""
    if tool_name in _TRACKED_TOOLS:
        _activity[key] = (tool_name, time.monotonic())


def mark_tool_end(key: str, tool_name: str) -> None:
    """工具执行结束时清除 (仅当条目仍是本工具, 防误删后继条目)。"""
    if tool_name in _TRACKED_TOOLS:
        current = _activity.get(key)
        if current is not None and current[0] == tool_name:
            del _activity[key]


def clear_activity(key: str) -> None:
    """回合结束/异常路径的兜底清理。"""
    _activity.pop(key, None)


def get_activity(key: str) -> str | None:
    """当前活动工具名 (web_search / web_fetch / ai_notes), 无活动或已过期返回 None。"""
    entry = _activity.get(key)
    if entry is None:
        return None
    tool_name, ts = entry
    if time.monotonic() - ts > _STALE_SECONDS:
        del _activity[key]
        return None
    return tool_name
