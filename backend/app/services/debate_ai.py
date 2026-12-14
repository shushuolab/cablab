"""出题与裁判使用有界 Agent；发言使用纯文本，审查与复盘使用结构化调用。"""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from uuid import UUID

from openai import APIError
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.prompts import debate_prompts as prompts
from app.schemas.debate import (
    DebateCustomCheck,
    DebateJudgment,
    DebateRecap,
    DebateSpeech,
    DebateSpeechReview,
    DebateTopic,
    DebateTopicReview,
)
from app.services.agent_runner import AgentBudgetExceededError, AgentRunner
from app.services.ai_call import (
    AIResponseError,
    call_ai_json,
    resolve_and_call_ai_json,
    resolve_and_call_ai_json_schema,
    resolve_and_call_ai_text,
)
from app.services.model_resolver import resolve_ai_call
from app.services.web_evidence import (
    WebEvidenceReader,
    model_context,
    observed_web_source,
    saved_web_sources,
    web_source_prompt,
)
from app.services.web_tools import register_web_tools

StageCallback = Callable[[str], Awaitable[None]]
logger = logging.getLogger(__name__)
PROMPT_VERSION = "debate-v4"
JUDGE_FACT_REVIEW_LIMIT = 2
JUDGE_FACT_REVIEW_TIMEOUT = 15


def context_kp_ids(context: dict) -> list[UUID]:
    points = context.get("knowledge_points") or context.get("topic", {}).get("knowledge_points") or []
    return [UUID(str(p["id"])) for p in points if p.get("id")]


def encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


async def run_judge(db: AsyncSession, user_id: UUID, context: dict) -> DebateJudgment:
    settings = get_settings()
    resolved = await resolve_ai_call(db=db, user_id=user_id, function_point="debate_judge", temperature=0.15)
    research_results: list[dict] = []
    result: DebateJudgment | None = None
    fact_review_attempts = 0
    last_review_candidate: DebateJudgment | None = None
    web_evidence = WebEvidenceReader(saved_web_sources(context.get("topic")))
    fetched = {source.url for source in web_evidence.sources}
    tool_count = 0
    tool_limit = settings.debate_judge_web_calls
    runner = AgentRunner(
        client=resolved.client,
        model=resolved.model,
        enable_thinking=resolved.enable_thinking,
        stream=resolved.enable_thinking,
        enable_search=False,
        request_timeout=20,
        user_profile_block="",
        tool_error_feedback=lambda _name, error: error,
        max_tool_corrections=1,
        tool_available=lambda name: (
            result is None and (name not in {"web_search", "web_fetch"} or tool_count < tool_limit)
        ),
    )
    from app.services.material_grounding import configure_agent, review_output

    evidence = await configure_agent(
        runner,
        db,
        user_id,
        context_kp_ids(context),
        output=lambda: result,
        snapshot=context.get("topic", {}).get("material_evidence"),
        web_evidence=web_evidence,
        validate_output=False,
    )
    if evidence and evidence.restricted:
        fetched.clear()
    prompt = prompts.JUDGE
    if evidence:
        prompt += '\nSaved material sources may use material_reference (actual evidence ID) and url="". Never fabricate an HTTP URL for a file.'

    def register(name, description, params, handler):
        async def bounded(args):
            nonlocal tool_count
            if result is not None:
                return "The result is final. Stop calling tools and finish."
            if tool_count >= tool_limit:
                return (
                    "Research budget exhausted. Submit using existing evidence; qualify uncertainty and never invent."
                )
            tool_count += 1
            text = await handler(args)
            research_results.append({"tool": name, "arguments": args.model_dump(), "result": text})
            if name == "web_fetch" and (source := observed_web_source(args.url, text)):
                fetched.add(source.url)
                web_evidence.add(source)
            return text

        runner.register_tool(name, description, params, bounded)

    register_web_tools(runner, include_search=True, fetch_max_chars=7000, register_fn=register)

    def accept(value: DebateJudgment) -> str:
        nonlocal result
        value._web_evidence = web_evidence.sources if not evidence or not evidence.restricted else ()
        result = value
        return "Result accepted. Stop calling tools and finish."

    async def submit(value: DebateJudgment) -> str:
        nonlocal fact_review_attempts, last_review_candidate
        if result is not None:
            return "The result is final. Stop calling tools and finish."
        verification = value.verification
        sources = verification.sources if verification else []
        material_refs = {source.material_reference for source in sources if source.material_reference}
        if material_refs and (not evidence or material_refs - evidence.observed):
            raise ValueError("只能引用当前实际读取的学习资料")
        urls = {source.url.strip() for source in sources if source.url}
        if not urls.issubset(fetched):
            raise ValueError("Sources must be URLs actually read and saved for this debate. Read or remove them.")
        if verification and verification.verdict != "uncertain" and not verification.sources:
            raise ValueError("A supported/refuted verdict needs actual read sources; otherwise return uncertain.")
        allowed = {m["id"] for m in context["recent_messages"]}
        if not {str(mid) for mid in value.evidence_message_ids}.issubset(allowed):
            raise ValueError("Evidence must reference actual supplied debate messages.")
        if (evidence or web_evidence.observed()) and fact_review_attempts < JUDGE_FACT_REVIEW_LIMIT:
            from app.services.material_grounding import MaterialContext

            fact_review_attempts += 1
            last_review_candidate = value
            try:
                async with asyncio.timeout(JUDGE_FACT_REVIEW_TIMEOUT):
                    issues = await review_output(
                        evidence or MaterialContext(user_id, {}, {}, []),
                        value,
                        external_evidence=web_evidence.observed(),
                    )
            except (TimeoutError, AIResponseError, APIError) as error:
                logger.warning("裁判事实审查未完成: attempt=%s error=%s", fact_review_attempts, type(error).__name__)
                issues = ["本轮事实审查未完成，请自查事实与来源后重新提交评分。"]
            except Exception:
                # Funding, database and programming failures are not a negative fact
                # verdict. They must not consume the two-review allowance.
                fact_review_attempts -= 1
                last_review_candidate = None
                raise
            if issues:
                if fact_review_attempts < JUDGE_FACT_REVIEW_LIMIT:
                    raise ValueError("资料事实校验未通过，请修改后重新提交一次：" + "；".join(issues))
                logger.warning("裁判事实审查两次未通过，保存第二次评分: issues=%s", issues)
        return accept(value)

    runner.register_tool(
        "submit_judgment", "Submit the complete validated result, then stop calling tools.", DebateJudgment, submit
    )

    async def complete(_text):
        return None if result is not None else ["Use submit_judgment to submit the complete validated result."]

    try:
        async with asyncio.timeout(settings.debate_judge_timeout):
            await runner.run(
                system_prompt=prompt,
                user_message=encode(model_context(context)),
                temperature=resolved.temperature,
                max_iterations=settings.debate_judge_iterations,
                max_tokens=1800,
                completion_check=complete,
                max_completion_rounds=1,
                finalize_on_budget=True,
                stop_when=lambda: result is not None,
            )
    except (AgentBudgetExceededError, TimeoutError) as exc:
        if result is not None:
            return result
        if fact_review_attempts >= JUDGE_FACT_REVIEW_LIMIT and last_review_candidate is not None:
            # The runner's overall timeout can interrupt its second audit. The candidate's
            # schema, source ownership and transcript references have already passed.
            logger.warning("裁判第二次事实审查被阶段时限中断，保存本次评分")
            accept(last_review_candidate)
            return last_review_candidate
        logger.info("辩论裁判预算耗尽，使用已有证据完成评分")
        history = getattr(exc, "messages", None) or [
            {"role": "user", "content": encode({**model_context(context), "research_results": research_results})}
        ]
        final_messages = [
            {
                "role": "system",
                "content": prompts.JUDGE_FINAL
                + prompts.JSON_OUTPUT_INSTRUCTION.format(schema=encode(DebateJudgment.model_json_schema())),
            },
            *[message for message in history if message["role"] != "system"],
            {
                "role": "user",
                "content": "Research is complete. Return the final judgment JSON now. Only these URLs were successfully read and may be cited in verification.sources: "
                + encode(sorted(fetched)),
            },
        ]
        if evidence:
            final_messages[0]["content"] += evidence.prompt()
        if web_evidence.sources and (not evidence or not evidence.restricted):
            final_messages[0]["content"] += web_source_prompt(web_evidence.observed())
        for attempt in range(2):
            # Give fact review its own bounded timeout rather than consuming the
            # correction's generation deadline and preventing a second result.
            async with asyncio.timeout(25):
                value = await call_ai_json(
                    client=resolved.client,
                    model=resolved.model,
                    messages=final_messages,
                    schema=DebateJudgment,
                    temperature=0.15,
                    enable_thinking=resolved.enable_thinking,
                    enable_search=False,
                    max_tokens=1800,
                    max_retries=2,
                )
            try:
                await submit(value)
            except ValueError as error:
                if attempt:
                    raise
                final_messages.extend(
                    [
                        {"role": "assistant", "content": encode(value.model_dump(mode="json"))},
                        {
                            "role": "user",
                            "content": f"Judgment rejected: {error} Correct the result using only successfully read sources. Do not research again. If unsupported, use uncertain and score the remaining reliable reasoning.",
                        },
                    ]
                )
            else:
                break
    if result is None:
        raise AIResponseError("AI 未提交有效产物")
    return result


async def prepare(db: AsyncSession, user_id: UUID, context: dict, on_stage: StageCallback) -> DebateTopic:
    from app.services.debate_preparation import prepare as prepare_topic

    return await prepare_topic(db, user_id, context, on_stage, review=review_topic)


async def check_custom_topic(db: AsyncSession, user_id: UUID, context: dict) -> DebateCustomCheck:
    public = {key: context[key] for key in ("goal", "knowledge_points", "custom_title")}
    return await ordinary(
        db, user_id, "debate_topic_review", prompts.CUSTOM_TOPIC_CHECK, public, DebateCustomCheck, grounded=False
    )


async def ordinary[T: BaseModel](
    db: AsyncSession,
    user_id: UUID,
    function: str,
    prompt: str,
    context: dict,
    schema: type[T],
    *,
    grounded: bool = True,
) -> T:
    messages = [{"role": "system", "content": prompt}, {"role": "user", "content": encode(model_context(context))}]
    messages[0]["content"] += prompts.JSON_OUTPUT_INSTRUCTION.format(schema=encode(schema.model_json_schema()))
    if not grounded:
        messages[0]["content"] += (
            "\n所有字符串内容使用简体中文，并遵守每个字段的字符上限。"
            "论证字段各用一句话概括，最多100字；issues每项最多60字。"
        )
    from app.services.material_grounding import generate_grounded, load_context

    ids = context_kp_ids(context)
    evidence = (
        await load_context(db, user_id, ids, snapshot=context.get("topic", {}).get("material_evidence"))
        if grounded
        else None
    )
    web_evidence = WebEvidenceReader(saved_web_sources(context.get("topic")))
    if grounded and (evidence or web_evidence.sources):
        value, _ = await generate_grounded(
            db,
            user_id,
            ids,
            function,
            messages,
            schema=schema,
            context=evidence,
            max_tokens=2200,
            web_evidence=web_evidence,
        )
        return value
    async with asyncio.timeout(65):
        if not grounded:
            return await resolve_and_call_ai_json_schema(
                db=db,
                user_id=user_id,
                function_point=function,
                messages=messages,
                schema=schema,
                temperature=0.15,
            )
        return await resolve_and_call_ai_json(
            db=db,
            user_id=user_id,
            function_point=function,
            messages=messages,
            schema=schema,
            temperature=0.15 if function in {"debate_judge", "debate_topic_review", "debate_speech_review"} else 0.6,
            max_retries=2,
            max_tokens=2200,
        )


def speech_messages(prompt: str, context: dict, side: str) -> list[dict]:
    """Build participant-relative dialogue without an output schema."""
    topic = context.get("topic", {})
    shared = {
        "topic": {
            key: topic[key]
            for key in ("title", "context", "pro_position", "con_position", "boundaries", "facts")
            if key in topic
        },
        "sources": [
            {key: source[key] for key in ("title", "url") if key in source} for source in context.get("sources", [])
        ],
        "previous_verifications": context.get("previous_verifications", []),
        "last_response": context.get("last_response", False),
    }
    if context.get("round_limit"):
        shared.update(round_number=context["round_number"], round_limit=context["round_limit"])
    messages = [{"role": "system", "content": prompts.SPEECH_CONTEXT.format(context=encode(shared)) + prompt}]
    turns = {turn["id"]: turn for turn in context.get("recent_messages", [])}
    for turn in sorted(turns.values(), key=lambda item: item["sequence"]):
        messages.append(
            {
                "role": "assistant" if turn["side"] == side else "user",
                "name": turn["side"],
                "content": turn["content"],
            }
        )
    if len(messages) == 1:
        messages.append({"role": "user", "content": prompts.OPENING_REQUEST})
    corrections = context.get("draft_corrections", [])
    if corrections:
        # These drafts were never spoken. Keep backend revision instructions out of participant history.
        messages[0]["content"] += prompts.SPEECH_CORRECTION.format(
            draft=encode(corrections[-1]["content"]),
            issues=encode(corrections[-1]["issues"]),
            assigned_position=encode(topic.get(f"{side}_position", "")),
        )
    return messages


async def speech(db: AsyncSession, user_id: UUID, context: dict, *, assist: bool = False) -> DebateSpeech:
    prompt = prompts.SPEECH
    side = context["side"]
    topic = context.get("topic", {})
    web_evidence = WebEvidenceReader(saved_web_sources(topic))
    if not assist:
        level = context.get("opponent_level", "standard")
        catalog = "\n".join(
            f"{i}. {key}: {behavior}" for i, (key, _label, behavior) in enumerate(prompts.OPPONENT_LEVELS, 1)
        )
        rank, selected, behavior = next(
            (i, key, behavior) for i, (key, _label, behavior) in enumerate(prompts.OPPONENT_LEVELS, 1) if key == level
        )
        prompt += prompts.OPPONENT_LEVEL_PROMPT.format(
            total=len(prompts.OPPONENT_LEVELS), catalog=catalog, rank=rank, selected=selected, behavior=behavior
        )
    prompt += prompts.POSITION_PROMPT.format(
        side=side,
        assigned_position=encode(topic.get(f"{side}_position", "")),
        opposing_position=encode(topic.get("con_position" if side == "pro" else "pro_position", "")),
    )
    corrections = []
    error = "AI 发言未通过立场检查，请重试"
    async with asyncio.timeout(65):
        for _attempt in range(3):
            from app.services.material_grounding import generate_grounded, load_context

            ids = context_kp_ids(context)
            evidence = await load_context(db, user_id, ids, snapshot=context.get("topic", {}).get("material_evidence"))
            if evidence or web_evidence.sources:
                content, _ = await generate_grounded(
                    db,
                    user_id,
                    ids,
                    "debate_assist" if assist else "debate_opponent",
                    speech_messages(prompt, {**context, "draft_corrections": corrections}, side),
                    context=evidence,
                    web_evidence=web_evidence,
                    temperature=0.6,
                    max_tokens=350,
                )
            else:
                content = await resolve_and_call_ai_text(
                    db=db,
                    user_id=user_id,
                    function_point="debate_assist" if assist else "debate_opponent",
                    messages=speech_messages(prompt, {**context, "draft_corrections": corrections}, side),
                    temperature=0.6,
                    max_tokens=350,
                )
            content = content.strip()
            if not content or len(content) > 120:
                corrections.append(
                    {
                        "content": content,
                        "issues": [
                            "Return one complete non-empty speech within 120 characters, including punctuation."
                        ],
                    }
                )
                error = "AI 发言未满足字数要求，请重试"
                continue
            value = DebateSpeech(content=content)
            review = await review_speech(
                db,
                user_id,
                {
                    "assigned_position": topic.get(f"{side}_position", ""),
                    "opposing_position": topic.get("con_position" if side == "pro" else "pro_position", ""),
                    "draft": value.content,
                },
            )
            if review.approved:
                return value
            corrections.append({"content": value.content, "issues": review.issues})
            error = "AI 发言未通过立场检查，请重试"
    raise AIResponseError(error)


async def review_speech(db: AsyncSession, user_id: UUID, context: dict) -> DebateSpeechReview:
    return await ordinary(
        db, user_id, "debate_speech_review", prompts.SPEECH_REVIEW, context, DebateSpeechReview, grounded=False
    )


async def review_topic(db: AsyncSession, user_id: UUID, context: dict) -> DebateTopicReview:
    return await ordinary(
        db, user_id, "debate_topic_review", prompts.TOPIC_REVIEW, context, DebateTopicReview, grounded=False
    )


async def judge(db: AsyncSession, user_id: UUID, context: dict) -> DebateJudgment:
    return await run_judge(db, user_id, context)


async def recap(db: AsyncSession, user_id: UUID, context: dict) -> DebateRecap:
    return await ordinary(db, user_id, "debate_recap", prompts.RECAP, context, DebateRecap)
