"""统一 AI 调用封装，支持 JSON 响应校验与自动重试。

提供以下核心函数：
- call_ai: 调用聊天模型并直接返回纯文本响应
- call_ai_json: 调用聊天模型并校验返回 JSON 是否符合 Pydantic Schema
- call_ai_json_schema: 使用 JSON Schema 严格约束输出并返回 Pydantic 对象
- call_ai_embedding: 调用嵌入模型获取文本向量
- resolve_and_call_ai_json: 按功能点解析模型后调用 AI（JSON 输出）
- resolve_and_call_ai_json_schema: 按功能点解析模型后调用 AI（严格 JSON Schema 输出）
- resolve_and_call_ai_text: 按功能点解析模型后调用 AI（纯文本输出）
- resolve_and_call_ai_embedding: 按功能点解析嵌入模型后生成向量

文本生成共用实例 LLM，向量和图像使用各自的模型。
"""

import json
import logging
import re
from uuid import UUID

from openai import AsyncOpenAI, ContentFilterFinishReasonError, LengthFinishReasonError, pydantic_function_tool
from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


class AIResponseError(Exception):
    """AI 响应为空、被拒绝、被截断或无法通过 Schema 校验。"""


def json_schema_response_format(schema: type[BaseModel]) -> dict:
    """Use the SDK's public strict-Pydantic converter for create/stream Agent calls.

    The SDK uses the same conversion for parse(). Reuse its schema construction
    instead of maintaining a separate recursive strict-schema implementation.
    """
    definition = pydantic_function_tool(schema)["function"]
    return {
        "type": "json_schema",
        "json_schema": {"name": schema.__name__, "strict": True, "schema": definition["parameters"]},
    }


async def resolve_and_call_ai_image(
    db: AsyncSession,
    user_id: UUID,
    prompt: str,
    images: list[str] | None = None,
    size: str = "768x512",
) -> dict:
    """使用实例配置的图像模型生成或编辑图片。"""
    from app.services.model_resolver import resolve_ai_call

    if images is not None and not images:
        raise ValueError("图像编辑需要提供参考图")
    resolved = await resolve_ai_call(db, user_id, "draw_lesson_image", temperature=0)
    extra = dict(resolved.extra_body)
    if "enable_thinking" in extra:
        extra["enable_thinking"] = resolved.enable_thinking
    if images:
        extra["image"] = images
    # 不对付费图片请求自动重试, 避免网络中断后重复生成。
    response = await resolved.client.with_options(timeout=600, max_retries=0).images.generate(
        model=resolved.model,
        prompt=prompt,
        size=size,
        n=1,
        extra_body=extra,
    )
    if not response.data or not response.data[0].url:
        raise AIResponseError("图片模型没有返回生成图片")
    return {
        "url": response.data[0].url,
        "model": resolved.model,
        "request_id": getattr(response, "_request_id", None),
        "usage": getattr(response, "usage", None),
    }


def strip_json_fence(text: str) -> str:
    """剥离可能的 markdown 代码围栏与 JSON 对象前后的多余文本。

    多个 Agent 场景 (问一问 / 引导式创建) 的 completion_check 共用:
    模型偶发把最终 JSON 包进代码围栏或附加说明文字, 先裁剪出 {...} 主体。
    """
    t = (text or "").strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", t)
        t = re.sub(r"\s*```$", "", t).strip()
    start, end = t.find("{"), t.rfind("}")
    if start != -1 and end > start:
        t = t[start : end + 1]
    return t


async def call_ai_json[T: BaseModel](
    client: AsyncOpenAI,
    model: str,
    messages: list[dict],
    schema: type[T],
    temperature: float = 0.7,
    enable_thinking: bool = False,
    max_retries: int = 3,
    max_tokens: int | None = None,
    enable_search: bool = False,
) -> T:
    """调用 AI 并返回符合 Pydantic Schema 的 JSON 对象。

    流程：
    1. 发送 messages 请求 JSON 格式输出
    2. 解析 AI 返回的 JSON 字符串
    3. 用 schema 进行校验
    4. 若失败则将错误信息追加到对话中再次请求（自动重试）
    5. 超过 max_retries 次仍失败则抛出 AIResponseError

    参数:
        client: AsyncOpenAI 客户端实例
        model: 模型名称
        messages: 对话消息列表
        schema: 期望返回的 Pydantic 模型类
        temperature: 采样温度（默认 0.7）
        enable_thinking: 是否启用深度思考模式
        max_retries: 最大重试次数（默认 3）
        enable_search: 是否启用联网搜索（百炼平台支持，默认关闭）
    """
    logger.info(
        "开始 AI JSON 调用，模型=%s，期望 schema=%s，重试上限=%d，thinking=%s，search=%s",
        model,
        schema.__name__,
        max_retries,
        enable_thinking,
        enable_search,
    )
    attempt_messages = list(messages)
    last_error: str | None = None

    for attempt in range(max_retries):
        logger.debug("第 %d/%d 次尝试...", attempt + 1, max_retries)
        extra_body: dict = {"enable_thinking": enable_thinking}
        if enable_search:
            extra_body["enable_search"] = True
        create_kwargs: dict = dict(
            model=model,
            messages=attempt_messages,
            response_format={"type": "json_object"},
            temperature=temperature,
            extra_body=extra_body,
        )
        if max_tokens is not None:
            create_kwargs["max_tokens"] = max_tokens
        resp = await client.chat.completions.create(**create_kwargs)
        raw = resp.choices[0].message.content
        if raw is None:
            last_error = "AI 返回了空内容（choices[0].message.content 为 None）"
            logger.warning(last_error)
            _append_correction(attempt_messages, last_error)
            continue

        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            last_error = f"JSON 解析失败: {e}"
            logger.warning(last_error)
            _append_correction(attempt_messages, last_error)
            continue

        try:
            validated = schema.model_validate(data)
            logger.info("AI JSON 调用成功，模型=%s，尝试次数=%d", model, attempt + 1)
            return validated
        except ValidationError as e:
            last_error = f"Schema 校验失败: {e}"
            logger.warning(last_error)
            _append_correction(attempt_messages, last_error)
            continue

    msg = f"AI 响应在 {max_retries} 次尝试后仍校验失败。最后一次错误: {last_error}"
    logger.error(msg)
    raise AIResponseError(msg)


async def call_ai_json_schema[T: BaseModel](
    client: AsyncOpenAI,
    model: str,
    messages: list[dict],
    schema: type[T],
    temperature: float = 0.7,
    enable_thinking: bool = False,
    enable_search: bool = False,
) -> T:
    """以 json_schema + strict 请求结构化输出，并由 SDK 校验为 schema 实例。

    仅迁移已确认支持 JSON Schema 及所需思考模式的模型/功能点。
    使用 SDK 的兼容入口（openai>=1.60），自动生成嵌套 strict Schema。
    不设置输出长度上限，避免截断 JSON；不做应用层重试，也不降级到 json_object。
    HTTP 错误（包括不支持此模式的 400）原样抛出；SDK 保留其原有传输重试。
    """
    logger.info(
        "开始 AI JSON Schema 调用，模型=%s，schema=%s，thinking=%s，search=%s",
        model,
        schema.__name__,
        enable_thinking,
        enable_search,
    )
    extra_body: dict = {"enable_thinking": enable_thinking}
    if enable_search:
        extra_body["enable_search"] = True
    try:
        response = await client.beta.chat.completions.parse(
            model=model,
            messages=messages,
            response_format=schema,
            temperature=temperature,
            extra_body=extra_body,
        )
    except LengthFinishReasonError as exc:
        raise AIResponseError("AI JSON Schema 响应被截断") from exc
    except ContentFilterFinishReasonError as exc:
        raise AIResponseError("AI JSON Schema 响应被内容过滤") from exc
    except (ValidationError, json.JSONDecodeError) as exc:
        raise AIResponseError("AI JSON Schema 响应未通过校验") from exc
    if not response.choices:
        raise AIResponseError("AI JSON Schema 返回了空候选列表")
    message = response.choices[0].message
    if message.refusal:
        raise AIResponseError("AI 拒绝生成 JSON Schema 响应")
    if message.parsed is None:
        raise AIResponseError("AI JSON Schema 返回了空内容")
    logger.info("AI JSON Schema 调用成功，模型=%s，schema=%s", model, schema.__name__)
    return message.parsed


def _append_correction(messages: list[dict], error: str) -> None:
    """向对话中追加一条纠正消息，引导 AI 返回合法 JSON。"""
    correction = (
        f"你的上一次回复未满足要求的格式。错误: {error}\n"
        "请返回一个严格符合原始说明中指定 Schema 的合法 JSON 对象。"
        "不要包含任何 Markdown 格式、解释或 JSON 对象之外的额外文本。"
    )
    messages.append({"role": "user", "content": correction})


async def call_ai(
    client: AsyncOpenAI,
    model: str,
    messages: list[dict],
    temperature: float = 0.7,
    enable_thinking: bool = False,
    max_tokens: int | None = None,
) -> str:
    """调用 AI 并直接返回纯文本响应，不要求 JSON 格式。

    适用于摘要、解释等文本输出场景。

    参数:
        client: AsyncOpenAI 客户端实例
        model: 模型名称
        messages: 对话消息列表
        temperature: 采样温度 (默认 0.7)
        enable_thinking: 是否启用深度思考模式
        max_tokens: 最大输出 token 数
    """
    logger.info("开始 AI 文本调用，模型=%s", model)
    create_kwargs: dict = dict(
        model=model,
        messages=messages,
        temperature=temperature,
        extra_body={"enable_thinking": enable_thinking},
    )
    if max_tokens is not None:
        create_kwargs["max_tokens"] = max_tokens

    resp = await client.chat.completions.create(**create_kwargs)
    content = resp.choices[0].message.content
    if not content:
        raise AIResponseError("AI returned empty content")

    logger.info("AI 文本调用成功，模型=%s，响应长度=%d", model, len(content))
    return content


async def call_ai_embedding(
    client: AsyncOpenAI,
    model: str,
    text: str,
    dimensions: int,
) -> list[float]:
    """为单条文本生成嵌入向量。失败时直接抛出异常。

    参数:
        client: AsyncOpenAI 客户端实例
        model: 嵌入模型名称
        text: 待编码文本
        dimensions: 输出向量维度
    """
    logger.debug("生成嵌入向量，模型=%s，文本长度=%d，维度=%d", model, len(text), dimensions)
    emb_resp = await client.embeddings.create(
        model=model,
        input=[text],
        dimensions=dimensions,
    )
    embedding = emb_resp.data[0].embedding
    logger.debug("嵌入向量生成成功，维度=%d", len(embedding))
    return embedding


async def resolve_and_call_ai_json[T: BaseModel](
    db: AsyncSession,
    user_id: UUID | None,
    function_point: str,
    messages: list[dict],
    schema: type[T],
    temperature: float = 0.7,
    max_retries: int = 3,
    max_tokens: int | None = None,
    enable_search: bool = False,
    enable_thinking: bool | None = None,
) -> T:
    """按功能点解析模型后调用 AI（JSON 输出）。

    enable_thinking 默认由调用场景决定；调用方可显式覆盖
    （用于预定课堂等对质量要求更高、可接受更长延迟的流水线）。

    enable_search: 是否启用联网搜索（百炼平台支持，默认关闭）。
    """
    from app.services.model_resolver import resolve_ai_call

    resolved = await resolve_ai_call(
        db=db,
        user_id=user_id,
        function_point=function_point,
        temperature=temperature,
    )
    from app.services.user_profile import inject_profile

    messages = inject_profile(messages, getattr(resolved, "user_profile_block", ""))
    thinking = resolved.enable_thinking if enable_thinking is None else enable_thinking
    return await call_ai_json(
        client=resolved.client,
        model=resolved.model,
        messages=messages,
        schema=schema,
        temperature=resolved.temperature,
        enable_thinking=thinking,
        max_retries=max_retries,
        max_tokens=max_tokens,
        enable_search=enable_search,
    )


async def resolve_and_call_ai_json_schema[T: BaseModel](
    db: AsyncSession,
    user_id: UUID | None,
    function_point: str,
    messages: list[dict],
    schema: type[T],
    temperature: float = 0.7,
    enable_search: bool = False,
    enable_thinking: bool | None = None,
) -> T:
    """使用实例 LLM 生成结构化回答，并保留用户画像和调用归属。

    与 resolve_and_call_ai_json 分开，供支持 JSON Schema 的功能点逐步迁移。
    enable_thinking 显式传入时覆盖功能点默认值（例如预约课堂强制思考）。
    """
    from app.services.model_resolver import resolve_ai_call
    from app.services.user_profile import inject_profile

    resolved = await resolve_ai_call(db=db, user_id=user_id, function_point=function_point, temperature=temperature)
    messages = inject_profile(messages, getattr(resolved, "user_profile_block", ""))
    thinking = resolved.enable_thinking if enable_thinking is None else enable_thinking
    return await call_ai_json_schema(
        client=resolved.client,
        model=resolved.model,
        messages=messages,
        schema=schema,
        temperature=resolved.temperature,
        enable_thinking=thinking,
        enable_search=enable_search,
    )


async def resolve_and_call_ai_text(
    db: AsyncSession,
    user_id: UUID | None,
    function_point: str,
    messages: list[dict],
    temperature: float = 0.7,
    max_tokens: int | None = None,
) -> str:
    """按功能点解析模型后调用 AI，返回纯文本。

    适用于只需要单个文本字段的场景（如答案解析），
    相比 JSON 结构化输出更省 token 且无需格式校验。
    """
    from app.services.model_resolver import resolve_ai_call

    resolved = await resolve_ai_call(
        db=db,
        user_id=user_id,
        function_point=function_point,
        temperature=temperature,
    )
    from app.services.user_profile import inject_profile

    messages = inject_profile(messages, getattr(resolved, "user_profile_block", ""))
    return await call_ai(
        client=resolved.client,
        model=resolved.model,
        messages=messages,
        temperature=resolved.temperature,
        enable_thinking=resolved.enable_thinking,
        max_tokens=max_tokens,
    )


async def resolve_and_call_ai_embedding(
    db: AsyncSession,
    text: str,
    user_id: UUID | None = None,
    function_point: str = "text_embedding",
) -> list[float]:
    """按功能点解析嵌入模型后生成文本向量。

    向量维度固定为 EMBEDDING_DIMENSIONS（与 pgvector 列宽一致）。
    """
    from app.models.question import EMBEDDING_DIMENSIONS
    from app.services.model_resolver import resolve_ai_call

    resolved = await resolve_ai_call(
        db=db,
        user_id=user_id,
        function_point=function_point,
        temperature=0.0,
    )
    return await call_ai_embedding(
        client=resolved.client,
        model=resolved.model,
        text=text,
        dimensions=EMBEDDING_DIMENSIONS,
    )
