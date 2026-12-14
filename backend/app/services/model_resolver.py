"""使用实例配置解析模型，并校验学习任务的归属。"""

from dataclasses import dataclass, field
from uuid import UUID

import httpx
from openai import AsyncOpenAI
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import ModelEndpoint, get_settings
from app.services.model_transport import DASHSCOPE_PARAMS_HEADER, GenerationTransport

_client_cache: dict[tuple[str, str], AsyncOpenAI] = {}


class FunctionPointNotConfiguredError(Exception):
    """当前操作需要的服务地址或模型 ID 尚未配置。"""

    def __init__(self, function_point: str, reason: str):
        self.function_point = function_point
        self.reason = reason
        super().__init__(f"功能点 {function_point} 模型未配置: {reason}")


@dataclass
class ResolvedAICall:
    """解析后的 AI 调用参数。"""

    client: AsyncOpenAI
    model: str
    temperature: float
    enable_thinking: bool
    user_profile_block: str = ""
    extra_body: dict = field(default_factory=dict)


def _get_or_create_client(base_url: str, api_key: str) -> AsyncOpenAI:
    """按 (base_url, api_key) 缓存 AsyncOpenAI 实例。"""
    key = (base_url, api_key)
    if key not in _client_cache:
        _client_cache[key] = AsyncOpenAI(
            base_url=base_url, api_key=api_key, http_client=httpx.AsyncClient(transport=GenerationTransport())
        )
    return _client_cache[key]


async def resolve_ai_call(
    db: AsyncSession,
    user_id: UUID | None,
    function_point: str,
    temperature: float,
) -> ResolvedAICall:
    endpoint = get_settings().model_endpoint(function_point)
    if not endpoint.base_url or not endpoint.model_name:
        raise FunctionPointNotConfiguredError(function_point, "请在实例配置文件中填写服务地址和模型 ID")
    resolved = ResolvedAICall(
        client=_bound_client(endpoint, user_id, function_point),
        model=endpoint.model_name,
        temperature=temperature,
        enable_thinking=function_point in {"easy_lesson_visual", "draw_lesson_animation"},
    )
    await _attach_user_profile(db, user_id, function_point, resolved)
    return resolved


async def _attach_user_profile(
    db: AsyncSession, user_id: UUID | None, function_point: str, resolved: ResolvedAICall
) -> None:
    if not user_id or not get_settings().user_profile_injection_enabled:
        return
    from app.services.user_profile import PROFILE_FUNCTIONS, build_user_profile_block

    # 语音会话在开始时加载一次，备注提取轮也无需个性化。
    if function_point in PROFILE_FUNCTIONS and function_point != "voice_chat":
        resolved.user_profile_block = await build_user_profile_block(db, user_id)


def _bound_client(model: ModelEndpoint, user_id: UUID | None, function_point: str):
    client = _get_or_create_client(model.base_url, model.api_key)
    headers = {}
    extension_setting = get_settings().ai_dashscope_extensions
    if isinstance(extension_setting, bool):
        headers[DASHSCOPE_PARAMS_HEADER] = "on" if extension_setting else "off"
    from app.core.generation_context import (
        DERIVED_FUNCTION_POINTS,
        REQUIRES_OPERATION_HEADER,
        current_generation_operation,
    )
    from app.services.ai_tracing import current_trace

    scope = current_trace.get()
    accepted = current_generation_operation.get()
    effective_user = user_id if user_id is not None else scope.user_id if scope else accepted[0] if accepted else None
    if effective_user is not None and function_point not in DERIVED_FUNCTION_POINTS:
        headers[REQUIRES_OPERATION_HEADER] = str(effective_user)
    return client.with_options(default_headers=headers) if headers else client
