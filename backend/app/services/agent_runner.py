"""通用 Agent 循环执行器，支持 tool-use。

提供 AgentRunner，一个模型无关的 agent 循环，可与任何 OpenAI-compatible API
(qwen, GPT, Claude 代理等) 配合使用。Agent 可使用调用方定义的工具，
自主决定执行流程。

核心循环:
  1. 发送消息给模型 (带 tools 参数)
  2. 如果模型返回 tool_calls，执行并把结果追加到对话，进入下一轮
  3. 如果模型没有返回 tool_calls (沉默)，视为它声明完工
  4. 调用方传入 completion_check 时，由它核对产物; 不合格则把缺陷清单回注为
     user 消息并继续循环，最多 max_completion_rounds 轮
  5. 重复直到沉默被接受或达到 max_iterations

完工协议采用「沉默即完成」而非内置 done 工具: 这与主流 function-calling 约定
和模型的训练分布一致，且不给模型一个无需任何产出就能终止循环的廉价出口。
代价是模型可能在什么都没做时就沉默，因此终止判定必须由调用方核对产物 ——
completion_check 就是这个核对点，它返回缺陷清单即可驳回本次完工声明。

stream=True 时以流式模式调用 (百炼平台的 thinking 模式要求流式输出);
enable_thinking=True 时模型每轮先输出思考过程 (reasoning_content),
思考内容会随 assistant 消息回传以支持多轮推理。
enable_search=True 时开启联网搜索 (百炼平台特性, 经 extra_body 传递):
平台按需自动检索并注入结果, 模型无需显式调用搜索工具;
与 stream + thinking + tool-use 同开已在 qwen 上实测可用。
request_timeout 为单次 API 请求超时秒数 (流式请求可能建立后长时间无数据块,
SDK 默认 600s 过长); max_turn_retries 对失败的轮次做有限重试后再放弃。
"""

import inspect
import json
import logging
import re
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any

from openai import AsyncOpenAI
from pydantic import BaseModel, ValidationError

logger = logging.getLogger(__name__)


class AgentError(Exception):
    """Agent 循环无法成功完成时抛出。"""


class AgentCompletionRejectedError(AgentError):
    """候选产物在修复次数用尽后仍被 completion_check 驳回。"""

    def __init__(self, deficiencies: list[str]):
        super().__init__("产物修复次数已用尽，最终校验未通过")
        self.deficiencies = deficiencies


class AgentBudgetExceededError(AgentError):
    """Iteration budget exhausted; distinct from transport and tool failures."""

    def __init__(self, message: str, *, messages: list[dict] | None = None):
        super().__init__(message)
        self.messages = messages or []


class AgentTool(BaseModel):
    """Agent 可调用的工具定义。"""

    name: str
    description: str
    parameters: type[BaseModel]


class AgentResult(BaseModel):
    """Agent 循环完成后的结果。"""

    # 最后一轮 assistant 消息的正文 (沉默收尾时模型说的话)。
    # 仅供诊断与调用方的启发式判断, 绝不自动并入产物: 它绕过了工具处理器的
    # 全部校验, 并入等于奖励协议漂移。
    final_text: str = ""
    iterations: int = 0
    total_tokens: int = 0
    # completion_check 驳回完工声明并回注缺陷的次数
    completion_rounds: int = 0


class ToolObservation(str):
    """Text tool result plus images observed after all tool replies, without changing old handlers."""

    images: list[str]

    def __new__(cls, value: str, images: list[str]):
        instance = super().__new__(cls, value)
        instance.images = images
        return instance


# 工具处理器类型: async (parsed_params) -> str
ToolHandler = Callable[[BaseModel], Coroutine[Any, Any, str]]

# 完工校验器类型: async (模型最后一轮正文) -> 缺陷清单 (空/None 表示通过)
CompletionCheck = Callable[[str], Coroutine[Any, Any, list[str] | None]]

# 已废弃的完工工具名。协议改为「沉默即完成」后不再注册该工具, 但习惯了
# agent 脚手架的模型仍可能幻觉出这个调用, 保留一条定向迁移提示比通用的
# unknown-tool 报错少浪费一轮。
_LEGACY_DONE_TOOL = "done"

_LEGACY_DONE_HINT = "The 'done' tool no longer exists. To finish, simply reply WITHOUT any tool calls."


def _tool_name_key(name: str) -> str:
    """仅用于已枚举的联网别名：忽略大小写、下划线、连字符和空白。"""
    return re.sub(r"[-_\s]", "", name.lower())


_WEB_TOOL_ALIASES = {
    "web_search": ("search_web", "search_pro", "web_search_tool", "search_web_tool"),
    "web_fetch": (
        "fetch_url",
        "url_fetch",
        "fetch_web",
        "fetch_page",
        "fetch_web_page",
        "read_url",
        "read_web_page",
        "web_fetch_tool",
    ),
}
_WEB_TOOL_ALIAS_TARGETS = {
    _tool_name_key(alias): canonical
    for canonical, aliases in _WEB_TOOL_ALIASES.items()
    for alias in (canonical, *aliases)
}


def _format_deficiency_message(deficiencies: list[str]) -> str:
    """把程序侧校验发现的缺陷格式化为回注给模型的 user 消息。"""
    lines = "\n".join(f"{i}. {d}" for i, d in enumerate(deficiencies, 1))
    return (
        "系统校验结果 (由程序判定产物, 不是你的自我评价): 当前产物尚未达标。\n"
        f"{lines}\n\n"
        "请继续使用工具修复上述问题。修复完成后直接停止调用工具即可, 系统会再次自动校验。\n"
        "注意: 只写在回复正文里、没有通过工具提交的内容不计入产物。"
    )


class AgentRunner:
    """模型无关的 Agent 循环执行器。

    用法::

        runner = AgentRunner(client=resolved.client, model=resolved.model)


        class MyParams(BaseModel):
            text: str = Field(description="input text")


        async def my_handler(params: MyParams) -> str:
            return f"Processed: {params.text}"


        runner.register_tool("process", "Process some text", MyParams, my_handler)

        result = await runner.run(
            system_prompt="You are a helpful agent.",
            user_message="Process the text 'hello'.",
        )
    """

    def __init__(
        self,
        client: AsyncOpenAI,
        model: str,
        enable_thinking: bool = False,
        stream: bool = False,
        enable_search: bool = False,
        request_timeout: float | None = None,
        max_turn_retries: int = 0,
        abort_on_tool_error: frozenset[str] = frozenset(),
        user_profile_block: str = "",
        tool_error_feedback: Callable[[str, str], str] | None = None,
        max_tool_corrections: int = 0,
        tool_available: Callable[[str], bool] | None = None,
        max_image_observations: int | None = None,
        extra_body: dict | None = None,
        extra_body_factory: Callable[[], dict] | None = None,
        history_transform: Callable[[list[dict]], list[dict]] | None = None,
        tool_error_groups: dict[str, str] | None = None,
        tool_observer: Callable[[str, dict, str], Awaitable[None] | None] | None = None,
        response_format: dict | None = None,
    ) -> None:
        self._response_format = response_format
        self._max_image_observations = max_image_observations
        self._extra_body = dict(extra_body or {})
        self._extra_body_factory = extra_body_factory
        self._history_transform = history_transform
        self._tool_error_groups = dict(tool_error_groups or {})
        self._tool_observer = tool_observer
        self._tool_available = tool_available
        self._user_profile_block = user_profile_block
        self._client = client
        self._model = model
        self._enable_thinking = enable_thinking
        self._stream = stream
        self._enable_search = enable_search
        self._request_timeout = request_timeout
        self._max_turn_retries = max_turn_retries
        self._abort_on_tool_error = abort_on_tool_error
        # 仅供失败无副作用、成功也只暂存的工具启用；未纠正的错误禁止正常收尾。
        self._tool_error_feedback = tool_error_feedback
        self._max_tool_corrections = max_tool_corrections
        self._tool_corrections = 0
        self._pending_tool_errors: set[str] = set()
        self._tools: list[AgentTool] = []
        self._handlers: dict[str, ToolHandler] = {}
        self._evidence_prompt = ""
        self._evidence_check: CompletionCheck | None = None
        self._restrict_web = False

    def bind_evidence(self, prompt: str, validator: CompletionCheck, *, restrict_web: bool = False) -> None:
        """Bind caller-owned source scope without changing ungrounded callers."""
        self._evidence_prompt, self._evidence_check, self._restrict_web = prompt, validator, restrict_web

    def register_tool(
        self,
        name: str,
        description: str,
        param_schema: type[BaseModel],
        handler: ToolHandler,
    ) -> None:
        """注册一个工具及其处理函数。

        Args:
            name: 工具唯一名称。
            description: 供模型阅读的工具描述。
            param_schema: 定义工具参数的 Pydantic 模型。
            handler: 异步函数，接收校验后的参数并返回字符串。
        """
        self._tools.append(AgentTool(name=name, description=description, parameters=param_schema))
        self._handlers[name] = handler

    def _canonical_tool_name(self, name: str) -> str:
        """精确注册名优先；仅对已注册的两个联网工具接受受控别名。"""
        if name in self._handlers:
            return name
        canonical = _WEB_TOOL_ALIAS_TARGETS.get(_tool_name_key(name))
        if canonical is not None and canonical in self._handlers:
            logger.info("Agent 工具别名归一: '%s' -> '%s'", name, canonical)
            return canonical
        return name

    def _canonicalize_tool_message(self, message: dict) -> dict:
        """在入历史前规范工具名；保留调用 ID、参数和思考内容，不修改调用方对象。"""
        if message.get("role") == "assistant" and message.get("tool_calls"):
            calls = []
            for call in message["tool_calls"]:
                function = call.get("function")
                if call.get("type", "function") == "function" and isinstance(function, dict):
                    name = function.get("name")
                    if isinstance(name, str):
                        canonical = self._canonical_tool_name(name)
                        if canonical != name:
                            call = {**call, "function": {**function, "name": canonical}}
                calls.append(call)
            return {**message, "tool_calls": calls}
        if message.get("role") == "tool" and isinstance(message.get("name"), str):
            return {**message, "name": self._canonical_tool_name(message["name"])}
        return message

    def _build_tool_definitions(self) -> list[dict]:
        """构建 OpenAI 兼容的工具定义列表。"""
        defs = []
        for tool in self._tools:
            if self._restrict_web and tool.name in {"web_search", "web_fetch"}:
                continue
            if self._tool_available and not self._tool_available(tool.name):
                continue
            defs.append(
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.parameters.model_json_schema(),
                    },
                }
            )
        return defs

    async def run(
        self,
        system_prompt: str = "",
        user_message: str = "",
        max_iterations: int = 15,
        temperature: float = 0.8,
        max_tokens: int | None = None,
        completion_check: CompletionCheck | None = None,
        max_completion_rounds: int = 2,
        messages: list[dict] | None = None,
        finalize_on_budget: bool = False,
        stop_when: Callable[[], bool] | None = None,
        max_total_tokens: int | None = None,
        strict_completion: bool = False,
        final_response_format: dict | None = None,
    ) -> AgentResult:
        """执行 Agent 循环。

        Args:
            system_prompt: Agent 的系统消息。
            user_message: 初始用户消息 / 任务描述。
            max_iterations: 最大 API 往返次数，超出后放弃。校验注入轮共用此预算。
            final_response_format: 在工具查询结束后单独请求结构化正文，避免供应商忽略与工具同传的 Schema。
            temperature: 采样温度。
            max_tokens: 每次 API 调用的最大输出 token 数。
            completion_check: 产物校验器。模型沉默 (不再调用工具) 时被调用,
                返回非空缺陷清单则驳回这次完工声明, 把清单回注为 user 消息并
                继续循环; 返回空/None 则接受。None 表示首次沉默即接受。
                回调自身抛异常时 fail-open (视为通过), 因为调用方在循环结束后
                通常还会再校验一次。
            max_completion_rounds: completion_check 最多驳回几次, 防回调写错
                导致无限 verify -> inject -> silence 循环。
            finalize_on_budget: 仅工具草稿调用方启用；最后一轮执行工具后通过 completion_check
                可直接完成。未纠正工具错误、校验失败或异常时不放行；默认行为不变。
            stop_when: Optional caller-owned predicate for a fully validated terminal tool result.
                Checked after each tool; skips remaining tools and an unnecessary model acknowledgement.
                Pending tool errors still prevent early completion. Default preserves the normal protocol.
            messages: 可选的完整初始消息列表 (多轮对话场景, 如问一问:
                system + 历史轮次 + 当前用户消息)。提供时忽略
                system_prompt/user_message, 循环仍在该列表上继续追加。

        Returns:
            AgentResult。final_text 是最后一轮 assistant 正文, completion_rounds
            是被驳回的次数。

        Raises:
            AgentError: 超过 max_iterations 或 API 调用失败时抛出。
        """
        if messages is None:
            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ]
        else:
            # 兼容调用方传入的完整工具历史，首轮请求也必须携带规范名称。
            messages = [self._canonicalize_tool_message(message) for message in messages]
        if self._evidence_prompt:
            messages = [*messages, {"role": "system", "content": self._evidence_prompt}]
        tools_enabled = True
        if self._evidence_check:
            original_check = completion_check

            async def grounded_check(text: str):
                nonlocal tools_enabled
                issues = await original_check(text) if original_check else None
                if issues:
                    return issues
                issues = await self._evidence_check(text)
                if issues:
                    tools_enabled = True
                return issues

            completion_check = grounded_check
            strict_completion = True
        if self._user_profile_block:
            from app.services.user_profile import inject_profile

            messages = inject_profile(messages, self._user_profile_block)
        self._tool_corrections = 0
        self._pending_tool_errors.clear()
        total_tokens = 0
        completion_rounds = 0

        for iteration in range(1, max_iterations + 1):
            if max_total_tokens is not None and total_tokens >= max_total_tokens:
                raise AgentBudgetExceededError(f"Agent 已达到本轮 token 预算 ({max_total_tokens})", messages=messages)
            logger.info(
                "Agent 循环第 %d/%d 次迭代，消息数=%d，累计 tokens=%d",
                iteration,
                max_iterations,
                len(messages),
                total_tokens,
            )

            tool_defs = self._build_tool_definitions() if tools_enabled else []
            selecting_tools = final_response_format is not None and bool(tool_defs)

            # Build request kwargs
            # enable_search 为百炼平台非标准参数, 条件式写入 extra_body
            # (镜像 ai_call.py 的做法, 避免向非百炼端点发送未知键)
            extra_body: dict = {
                **self._extra_body,
                **(self._extra_body_factory() if self._extra_body_factory else {}),
                "enable_thinking": self._enable_thinking,
            }
            if self._enable_search:
                extra_body["enable_search"] = True
            if self._restrict_web:
                extra_body["enable_search"] = False
            turn_messages = self._history_transform(messages) if self._history_transform else messages
            if selecting_tools:
                # Scope this instruction to the tool request. The final call sees the original task and tool results.
                turn_messages = [
                    *turn_messages,
                    {
                        "role": "user",
                        "content": "现在只判断是否还需要用工具查询。需要时调用工具，资料充分时仅回复 READY。",
                    },
                ]
            create_kwargs: dict = dict(
                model=self._model,
                messages=turn_messages,
                temperature=temperature,
                extra_body=extra_body,
            )
            if final_response_format is not None and not selecting_tools:
                create_kwargs["response_format"] = final_response_format
                extra_body["enable_search"] = False
            elif self._response_format is not None and not selecting_tools:
                create_kwargs["response_format"] = self._response_format
            # 未注册工具时不传 tools (空数组在部分 OpenAI 兼容端点会报错)
            if tool_defs:
                create_kwargs["tools"] = tool_defs
            if max_tokens is not None:
                create_kwargs["max_tokens"] = max_tokens
            if self._request_timeout is not None:
                create_kwargs["timeout"] = self._request_timeout

            # 轮级重试: 单次挂起/网络抖动不应终结整个 Agent 循环
            # (流式请求可能建立后长时间无数据块, 默认 600s 超时过长)
            msg_dict: dict | None = None
            turn_tokens = 0
            last_exc: Exception | None = None
            for attempt in range(1, self._max_turn_retries + 2):
                try:
                    if self._stream:
                        msg_dict, turn_tokens = await self._run_stream_turn(create_kwargs, iteration)
                    else:
                        msg_dict, turn_tokens = await self._run_blocking_turn(create_kwargs)
                    last_exc = None
                    break
                except Exception as exc:
                    last_exc = exc
                    # The local worker has already bounded repair attempts. Unknown outcomes must not resubmit.
                    response = getattr(exc, "response", None)
                    body = getattr(exc, "body", None)
                    if (response is not None and response.headers.get("x-should-retry") == "false") or (
                        isinstance(body, dict) and body.get("cablab_worker_non_retryable") is True
                    ):
                        break
                    if attempt <= self._max_turn_retries:
                        logger.warning(
                            "Agent 第 %d 次迭代 API 调用失败 (尝试 %d/%d): %s: %s — 重试",
                            iteration,
                            attempt,
                            self._max_turn_retries + 1,
                            type(exc).__name__,
                            exc,
                        )
            if last_exc is not None or msg_dict is None:
                raise AgentError(
                    f"第 {iteration} 次迭代 API 调用失败 (已重试 {attempt - 1} 次): "
                    f"{type(last_exc).__name__}: {last_exc}"
                ) from last_exc

            # Track token usage
            total_tokens += turn_tokens

            # 流式名称分片已在本轮收齐；先归一，再保存和执行，后续请求始终回传规范名。
            msg_dict = self._canonicalize_tool_message(msg_dict)
            tool_calls = msg_dict.get("tool_calls")
            if not tool_calls and self._pending_tool_errors:
                raise AgentError(f"工具调用尚未纠正，不能完成本轮：{', '.join(sorted(self._pending_tool_errors))}")
            if selecting_tools and not tool_calls:
                tools_enabled = False
                continue
            if final_response_format is not None and not selecting_tools and tool_calls:
                raise AgentError("模型在结构化回复阶段返回了未提供的工具调用")

            messages.append(msg_dict)
            if not tool_calls:
                final_text = msg_dict.get("content") or ""
                deficiencies: list[str] | None = None

                if completion_check is not None and (completion_rounds < max_completion_rounds or strict_completion):
                    try:
                        deficiencies = await completion_check(final_text)
                    except Exception as exc:
                        if strict_completion:
                            logger.exception("严格完工校验异常，未交付产物")
                            raise AgentError("最终产物校验失败，未交付内容") from exc
                        # fail-open: 调用方在循环结束后还会再核对一次产物
                        logger.exception("completion_check 回调异常, 视为通过")
                        deficiencies = None
                elif completion_check is not None:
                    logger.warning("校验注入轮次已达上限 (%d), 接受当前产物", max_completion_rounds)

                if not deficiencies:
                    logger.info(
                        "Agent 在第 %d 次迭代沉默收尾，累计 tokens=%d，校验注入=%d 轮",
                        iteration,
                        total_tokens,
                        completion_rounds,
                    )
                    return AgentResult(
                        final_text=final_text,
                        iterations=iteration,
                        total_tokens=total_tokens,
                        completion_rounds=completion_rounds,
                    )

                if strict_completion and completion_rounds >= max_completion_rounds:
                    raise AgentCompletionRejectedError(deficiencies)
                # 产物不达标: 驳回完工声明, 把具体缺陷回注后在同一会话继续
                completion_rounds += 1
                if final_response_format is not None:
                    feedback = "\n".join(deficiencies)
                elif self._response_format is not None:
                    feedback = "请根据以下意见修订，并在最终回复中按约定格式给出完整内容。\n" + "\n".join(deficiencies)
                else:
                    feedback = _format_deficiency_message(deficiencies)
                messages.append({"role": "user", "content": feedback})
                logger.warning(
                    "第 %d 次迭代产物校验未通过，注入 %d 条缺陷并续跑 (第 %d/%d 轮)",
                    iteration,
                    len(deficiencies),
                    completion_rounds,
                    max_completion_rounds,
                )
                continue

            # Execute each tool call
            tool_results: list[dict] = []
            observations: list[dict] = []
            for tc in tool_calls:
                func_name = tc["function"]["name"]
                func_args_str = tc["function"]["arguments"]
                call_id = tc["id"]

                logger.info(
                    "Agent 调用工具 '%s' (call_id=%s)，参数=%s",
                    func_name,
                    call_id,
                    func_args_str[:200],
                )

                result_str = await self._execute_tool(func_name, func_args_str)
                tool_results.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": result_str,
                    }
                )
                if isinstance(result_str, ToolObservation) and result_str.images:
                    observations.append(
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": f"工具 {func_name} 的实际视觉结果，关联调用 {call_id}。"},
                                *[{"type": "image_url", "image_url": {"url": url}} for url in result_str.images],
                            ],
                        }
                    )
                if stop_when is not None and stop_when() and not self._pending_tool_errors:
                    if self._evidence_check:
                        issues = await self._evidence_check("")
                        if issues:
                            raise AgentError("最终资料事实校验未通过：" + "; ".join(issues))
                    return AgentResult(
                        iterations=iteration, total_tokens=total_tokens, completion_rounds=completion_rounds
                    )

            # Append all tool results to message history
            messages.extend(tool_results)
            messages.extend(observations)
            if self._max_image_observations is not None:
                visual_messages = [
                    m
                    for m in messages
                    if isinstance(m.get("content"), list) and any(c.get("type") == "image_url" for c in m["content"])
                ]
                for old in visual_messages[: -self._max_image_observations]:
                    old["content"] = [
                        {"type": "text", "text": "较早的工具图片已移出上下文；需要复查时请重新查看对应场景。"}
                    ]

        # 仅显式采用工具草稿协议的调用方启用；最后一轮提交的有效草稿仍可校验收尾。
        if finalize_on_budget and completion_check is not None and not self._pending_tool_errors:
            try:
                deficiencies = await completion_check("")
            except Exception as exc:
                raise AgentError(f"预算结束时产物校验失败: {exc}") from exc
            if not deficiencies:
                return AgentResult(
                    iterations=max_iterations, total_tokens=total_tokens, completion_rounds=completion_rounds
                )

        # If we get here, max_iterations was exceeded
        raise AgentBudgetExceededError(
            f"Agent 循环超过最大迭代次数 ({max_iterations})，"
            f"累计消耗 tokens={total_tokens}。Agent 可能陷入循环或任务过于复杂。",
            messages=messages,
        )

    async def _run_blocking_turn(self, create_kwargs: dict) -> tuple[dict, int]:
        """非流式单轮调用。返回 (assistant 消息 dict, 本轮 token 数)。"""
        response = await self._client.chat.completions.create(**create_kwargs)
        assistant_message = response.choices[0].message
        turn_tokens = response.usage.total_tokens if response.usage else 0

        msg_dict: dict = {"role": "assistant", "content": assistant_message.content or ""}
        reasoning = getattr(assistant_message, "reasoning_content", None)
        if reasoning:
            # 回传思考内容, 保持多轮推理上下文完整
            msg_dict["reasoning_content"] = reasoning
        if assistant_message.tool_calls:
            msg_dict["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {
                        "name": tc.function.name,
                        "arguments": tc.function.arguments,
                    },
                }
                for tc in assistant_message.tool_calls
            ]
        return msg_dict, turn_tokens

    async def _run_stream_turn(self, create_kwargs: dict, iteration: int) -> tuple[dict, int]:
        """流式单轮调用: 累积增量块后拼装出与非流式一致的 assistant 消息。

        thinking 模式下先收到 reasoning_content 增量, 再收到正文或工具调用增量;
        tool_calls 按 index 累积拼接 (id/name 通常一次到达, arguments 为增量)。
        """
        stream_kwargs = dict(create_kwargs)
        stream_kwargs["stream"] = True
        stream_kwargs["stream_options"] = {"include_usage": True}

        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_calls_acc: dict[int, dict] = {}
        turn_tokens = 0

        stream = await self._client.chat.completions.create(**stream_kwargs)
        try:
            async for chunk in stream:
                if getattr(chunk, "usage", None) is not None and chunk.usage is not None:
                    turn_tokens = chunk.usage.total_tokens or 0
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                reasoning_piece = getattr(delta, "reasoning_content", None)
                if reasoning_piece:
                    reasoning_parts.append(reasoning_piece)
                if delta.content:
                    content_parts.append(delta.content)
                if delta.tool_calls:
                    for tc_delta in delta.tool_calls:
                        idx = tc_delta.index if tc_delta.index is not None else 0
                        entry = tool_calls_acc.setdefault(
                            idx,
                            {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                        )
                        if tc_delta.id:
                            entry["id"] = tc_delta.id
                        if tc_delta.function:
                            if tc_delta.function.name:
                                entry["function"]["name"] += tc_delta.function.name
                            if tc_delta.function.arguments:
                                entry["function"]["arguments"] += tc_delta.function.arguments
        finally:
            close = getattr(stream, "close", None) or getattr(stream, "aclose", None)
            if close is not None:
                import inspect

                result = close()
                if inspect.isawaitable(result):
                    await result

        msg_dict: dict = {"role": "assistant", "content": "".join(content_parts)}
        reasoning_len = sum(len(p) for p in reasoning_parts)
        if reasoning_parts:
            msg_dict["reasoning_content"] = "".join(reasoning_parts)
        if tool_calls_acc:
            msg_dict["tool_calls"] = [tool_calls_acc[idx] for idx in sorted(tool_calls_acc)]
        logger.info(
            "Agent 流式第 %d 轮完成: 思考=%d 字, 正文=%d 字, 工具调用=%d 个",
            iteration,
            reasoning_len,
            len(msg_dict["content"]),
            len(tool_calls_acc),
        )
        return msg_dict, turn_tokens

    async def _execute_tool(self, func_name: str, func_args_str: str) -> str:
        """解析参数并执行已注册的工具处理器。"""
        func_name = self._canonical_tool_name(func_name)
        if self._restrict_web and func_name in {"web_search", "web_fetch"}:
            return self._tool_error(func_name, "当前学习仅允许读取已保存的学习资料，不能联网。")
        # 迁移提示: 协议已改为「沉默即完成」, 但模型仍可能幻觉出旧的 done 调用
        if func_name == _LEGACY_DONE_TOOL and func_name not in self._handlers:
            logger.warning("模型调用了已废弃的 'done' 工具，返回迁移提示")
            return _LEGACY_DONE_HINT

        # Find the tool
        tool_def = next((t for t in self._tools if t.name == func_name), None)
        if tool_def is None:
            error_msg = f"Unknown tool: '{func_name}'. Available tools: {[t.name for t in self._tools]}"
            logger.warning("未知工具: '%s'，可用工具: %s", func_name, [t.name for t in self._tools])
            return self._tool_error(func_name, error_msg)

        if self._tool_available and not self._tool_available(func_name):
            return f"工具 {func_name} 当前不可用（调用预算已用完）。请根据已有工具结果完成任务，不要再次调用。"

        # Parse arguments
        try:
            raw_args = json.loads(func_args_str) if func_args_str else {}
        except json.JSONDecodeError as e:
            error_msg = f"Invalid JSON arguments for tool '{func_name}': {e}"
            logger.warning("工具 '%s' 参数 JSON 解析失败: %s", func_name, e)
            return self._tool_error(func_name, error_msg, recoverable=True)

        # Validate against schema
        try:
            params = tool_def.parameters.model_validate(raw_args)
        except Exception as e:
            error_msg = f"Parameter validation failed for tool '{func_name}': {e}"
            logger.warning("工具 '%s' 参数校验失败: %s", func_name, e)
            if self._tool_error_feedback and isinstance(e, ValidationError):
                issues = [
                    {"field": ".".join(map(str, issue["loc"])) or "arguments", "message": issue["msg"]}
                    for issue in e.errors(include_url=False, include_input=False, include_context=False)
                ]
                error_msg = "; ".join(f"{issue['field']}: {issue['message']}" for issue in issues)
            return self._tool_error(func_name, error_msg, recoverable=isinstance(e, ValueError))

        # Execute handler
        handler = self._handlers[func_name]
        try:
            result = await handler(params)
            if self._tool_observer:
                observation = self._tool_observer(func_name, params.model_dump(mode="json", exclude_unset=True), result)
                if inspect.isawaitable(observation):
                    await observation
            self._pending_tool_errors.discard(self._tool_error_groups.get(func_name, func_name))
            logger.info("工具 '%s' 执行成功，返回 %d 字", func_name, len(result))
            return result
        except Exception as e:
            error_msg = f"Tool '{func_name}' execution error: {type(e).__name__}: {e}"
            logger.exception("工具 '%s' 处理器抛出异常", func_name)
            return self._tool_error(func_name, error_msg, recoverable=isinstance(e, ValueError))

    def _tool_error(self, func_name: str, message: str, *, recoverable: bool = False) -> str:
        if func_name in self._abort_on_tool_error:
            if recoverable and self._tool_error_feedback and self._tool_corrections < self._max_tool_corrections:
                self._tool_corrections += 1
                self._pending_tool_errors.add(self._tool_error_groups.get(func_name, func_name))
                return self._tool_error_feedback(func_name, message)
            raise AgentError(message)
        return message
