"""请求、后台生成和模型调用共用的跟踪标识。"""

from dataclasses import dataclass


@dataclass(frozen=True)
class TraceContext:
    trace_id: str
    user_id: str | None = None
    operation_id: str | None = None
    parent_trace_id: str | None = None
