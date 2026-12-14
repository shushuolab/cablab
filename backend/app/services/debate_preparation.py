"""Read-only research, schema-constrained authoring, then independent review."""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Literal
from uuid import UUID

from pydantic import Field, create_model
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.prompts import debate_prompts as prompts
from app.schemas.debate import DebateSource, DebateTopic, DebateTopicReview
from app.services.agent_runner import AgentBudgetExceededError, AgentRunner
from app.services.ai_call import call_ai_json_schema
from app.services.material_grounding import MaterialContext, configure_agent, review_output
from app.services.model_resolver import resolve_ai_call
from app.services.web_evidence import WebEvidenceReader, observed_web_source
from app.services.web_tools import register_web_tools

REVIEW_LIMIT = 3
logger = logging.getLogger(__name__)


def topic_schema(kp_ids: set[str], urls: set[str], material_refs: set[str]) -> type[DebateTopic]:
    reference_type = Literal[tuple(sorted(material_refs))] | None if material_refs else type(None)
    source = create_model(
        "ReadDebateSource",
        __base__=DebateSource,
        url=(Literal[tuple(["", *sorted(urls)])], Field(default="")),
        material_reference=(reference_type, Field(default=None)),
    )
    point_type = list[Literal[tuple(sorted(kp_ids))]] if kp_ids else list[str]
    return create_model(
        "PreparedDebateTopic",
        __base__=DebateTopic,
        kp_ids=(point_type, Field(default_factory=list, max_length=3 if kp_ids else 0)),
        sources=(list[source], Field(default_factory=list, max_length=6 if urls or material_refs else 0)),
    )


async def prepare(
    db: AsyncSession,
    user_id: UUID,
    context: dict,
    on_stage: Callable[[str], Awaitable[None]] | None,
    *,
    review: Callable[[AsyncSession, UUID, dict], Awaitable[DebateTopicReview]],
) -> DebateTopic:
    settings = get_settings()
    resolved = await resolve_ai_call(db=db, user_id=user_id, function_point="debate_prepare", temperature=0.4)
    research: list[dict] = []
    web_evidence = WebEvidenceReader()
    web_calls = 0

    def observe(name: str, args: dict, result: str) -> None:
        research.append({"tool": name, "arguments": args, "result": str(result)})
        if name == "web_fetch" and (source := observed_web_source(args["url"], str(result))):
            web_evidence.add(source)

    runner = AgentRunner(
        client=resolved.client,
        model=resolved.model,
        enable_thinking=resolved.enable_thinking,
        stream=resolved.enable_thinking,
        enable_search=False,
        request_timeout=40,
        user_profile_block=resolved.user_profile_block,
        tool_observer=observe,
        tool_available=lambda name: (
            name not in {"web_search", "web_fetch"} or web_calls < settings.debate_prepare_web_calls
        ),
    )
    kp_ids = [UUID(str(kp["id"])) for kp in context["knowledge_points"]]
    evidence = await configure_agent(runner, db, user_id, kp_ids, validate_output=False)
    # The evidence/model snapshot is complete; no read transaction spans research.
    await db.commit()

    def register(name, description, params, handler):
        async def bounded(args):
            nonlocal web_calls
            if web_calls >= settings.debate_prepare_web_calls:
                return "Research budget exhausted. Finish with existing evidence; never invent sources."
            web_calls += 1
            if on_stage:
                await on_stage("researching")
            text = await handler(args)
            return text

        runner.register_tool(name, description, params, bounded)

    register_web_tools(runner, include_search=True, fetch_max_chars=7000, register_fn=register)
    prompt = prompts.PREPARE_CUSTOM if context.get("custom_title") else prompts.PREPARE
    async with asyncio.timeout(settings.debate_prepare_timeout):
        # Authoring and review retain the former total model-turn ceiling: N + 3.
        # Research never repeats when a candidate needs revision.
        try:
            notes = await runner.run(
                system_prompt=prompts.PREPARE_RESEARCH,
                user_message=json.dumps(context, ensure_ascii=False),
                temperature=resolved.temperature,
                max_iterations=max(1, settings.debate_prepare_iterations - REVIEW_LIMIT),
                max_tokens=3500,
            )
            research_notes = notes.final_text
        except AgentBudgetExceededError:
            research_notes = "Research turn budget exhausted. Use only the observed evidence below."

        payload = {**context, "research_results": research, "research_notes": research_notes}
        messages = [{"role": "system", "content": prompt}]
        if evidence:
            # Include exact read blocks, including ones outside the preloaded index.
            messages.append(
                {
                    "role": "system",
                    "content": evidence.prompt()
                    + "\nActually observed evidence: "
                    + json.dumps([evidence.blocks[ref] for ref in sorted(evidence.observed)], ensure_ascii=False),
                }
            )
        messages.append({"role": "user", "content": json.dumps(payload, ensure_ascii=False)})
        allowed_kps = {str(kp["id"]) for kp in context["knowledge_points"]}
        permitted_web = () if evidence and evidence.restricted else web_evidence.sources
        permitted_urls = {source.url for source in permitted_web}
        schema = topic_schema(allowed_kps, permitted_urls, evidence.observed if evidence else set())
        for _attempt in range(REVIEW_LIMIT):
            await db.commit()
            if on_stage:
                await on_stage("designing")
            candidate = await call_ai_json_schema(
                client=resolved.client.with_options(max_retries=0, timeout=40),
                model=resolved.model,
                messages=messages,
                schema=schema,
                temperature=resolved.temperature,
                enable_thinking=resolved.enable_thinking,
            )
            candidate = DebateTopic.model_validate(candidate.model_dump(mode="json"))
            issues = []
            if {str(kid) for kid in candidate.kp_ids} - allowed_kps:
                issues.append("Only supplied knowledge-point IDs are allowed.")
            if (
                candidate.suitable
                and context.get("custom_title")
                and (candidate.title != context["custom_title"] or not candidate.boundaries)
            ):
                issues.append("Keep custom_title verbatim and provide at least one discussion boundary.")
            urls = {source.url.strip() for source in candidate.sources if source.url}
            if not urls.issubset(permitted_urls):
                issues.append("Sources must be URLs successfully read by web_fetch in this run. Remove unread URLs.")
            refs = {source.material_reference for source in candidate.sources if source.material_reference}
            if refs and (not evidence or refs - evidence.observed):
                issues.append("Only actually read material_reference IDs are allowed.")
            if not issues and candidate.suitable:
                if on_stage:
                    await on_stage("polishing")
                selected = {str(kid) for kid in candidate.kp_ids}
                review_result = await review(
                    db,
                    user_id,
                    {
                        "goal": context.get("goal", ""),
                        "knowledge_points": [kp for kp in context["knowledge_points"] if str(kp["id"]) in selected],
                        "recent_topics": context.get("recent_topics", []),
                        "candidate": candidate.model_dump(mode="json", exclude={"reason"}),
                        "observed_web_sources": [source.model_dump(mode="json") for source in permitted_web],
                    },
                )
                if not review_result.approved:
                    issues.extend(review_result.issues or ["Independent topic quality review did not approve."])
            if not issues and (evidence or permitted_web):
                review_context = evidence or MaterialContext(user_id, {}, {}, [])
                issues.extend(await review_output(review_context, candidate, external_evidence=permitted_web))
            if not issues:
                candidate._web_evidence = tuple(permitted_web)
                return candidate
            logger.info("辩题候选未通过第 %d 次校验：%s", _attempt + 1, issues)
            messages.extend(
                [
                    {"role": "assistant", "content": candidate.model_dump_json()},
                    {
                        "role": "user",
                        "content": "Revise the COMPLETE candidate using existing research only. Resolve every issue: "
                        + json.dumps(issues, ensure_ascii=False),
                    },
                ]
            )
    return DebateTopic(
        suitable=False,
        reason="这个题目暂未形成双方都能合理论证的场景，请调整辩题后再试。"
        if context.get("custom_title")
        else "暂未形成双方都能合理论证的辩题，请换个学习目标试试。",
    )
