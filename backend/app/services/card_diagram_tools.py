"""知识卡的四个受控工具。只修改内存草稿，成功完工后由原 worker 一次性保存。"""

import json
from collections.abc import Callable

from app.schemas.card_diagram import (
    CARD_BRIEF_TARGET,
    CARD_TOTAL_TARGET,
    CardDiagram,
    CardOverviewParams,
    ComparisonDiagram,
    ComparisonParams,
    GroupsDiagram,
    GroupsParams,
    StepsDiagram,
    StepsParams,
    card_text_lengths,
)
from app.services.agent_runner import AgentRunner

CARD_WRITE_TOOLS = frozenset({"set_card_overview", "add_steps", "add_groups", "add_comparison"})
CARD_TOOL_NAMES = CARD_WRITE_TOOLS


class CardLengthError(ValueError):
    """仅建议篇幅超限；结构错误和安全上限不能通过此路径放行。"""


class CardDraft:
    def __init__(self, on_change: Callable[[], None] | None = None) -> None:
        self.on_change = on_change
        self.overview: CardOverviewParams | None = None
        self.diagram: CardDiagram | None = None
        self.calls: list[str] = []

    def build(self, *, enforce_length: bool = True) -> dict:
        if self.overview is None:
            raise ValueError("请先调用 set_card_overview 提交卡片概览。正文回复不计入卡片。")
        data = self.overview.model_dump()
        explanation = data.pop("explanation")
        data.update(
            version=2,
            sections=[{"heading": "核心理解", "body_markdown": explanation}] if explanation else [],
            diagram=self.diagram.model_dump() if self.diagram else None,
        )
        if not explanation and self.diagram is None:
            raise ValueError("请提供简短 explanation 或一个图解，不能只有一句结论。")
        brief, total = self.text_lengths()
        if enforce_length and (brief > CARD_BRIEF_TARGET or total > CARD_TOTAL_TARGET):
            raise CardLengthError(
                f"当前概览与图解简述 {brief}/{CARD_BRIEF_TARGET} 字符，整卡含详情 {total}/{CARD_TOTAL_TARGET} 字符。请精简重复表达，或将补充解释移入 detail。"
            )
        return data

    def text_lengths(self) -> tuple[int, int]:
        overview = self.overview or CardOverviewParams(one_liner="待生成")
        return card_text_lengths(
            overview.one_liner, overview.key_terms, overview.explanation, overview.key_reminder, self.diagram
        )

    def feedback(self, message: str) -> str:
        if self.on_change:
            self.on_change()
        brief, total = self.text_lengths()
        return json.dumps(
            {
                "ok": True,
                "message": message,
                "brief_chars": brief,
                "total_chars": total,
                "brief_target": CARD_BRIEF_TARGET,
                "total_target": CARD_TOTAL_TARGET,
            },
            ensure_ascii=False,
        )

    def register(self, runner: AgentRunner) -> None:
        async def overview(params: CardOverviewParams) -> str:
            self.overview = params
            self.calls.append("set_card_overview")
            return self.feedback("概览已暂存；可按需添加一个图解。请留意字符计数。")

        async def diagram(params, kind):
            candidate = kind(**params.model_dump())
            self.diagram = candidate
            self.calls.append(f"add_{candidate.kind}")
            return self.feedback("图解已暂存，替换此前图解；请留意字符计数。")

        async def steps(params: StepsParams) -> str:
            return await diagram(params, StepsDiagram)

        async def groups(params: GroupsParams) -> str:
            return await diagram(params, GroupsDiagram)

        async def comparison(params: ComparisonParams) -> str:
            return await diagram(params, ComparisonDiagram)

        runner.register_tool(
            "set_card_overview",
            "设置当前知识卡概览（必须调用）。一句结论、至多4个关键词、可选简短解释和关键提醒。"
            "不重复图解内容。再次调用覆盖概览；不清除图解。没有图解时用 explanation 讲清楚。",
            CardOverviewParams,
            overview,
        )
        runner.register_tool(
            "add_steps",
            "添加2-6步的有序图解，数组决定顺序，程序绘制箭头；点击展开 detail。"
            "仅用于确有先后的过程。再次添加任意图解会替换原图，全卡最多一张。",
            StepsParams,
            steps,
        )
        runner.register_tool(
            "add_groups",
            "添加2-4个并列分组，每组1-5项；程序提供折叠分组和条目详情。"
            "适用于分类与组成，不暗示先后或因果。替换原图，全卡最多一张。",
            GroupsParams,
            groups,
        )
        runner.register_tool(
            "add_comparison",
            "添加2-3个对象、2-4个共同维度的对照图。values严格按dimensions顺序填写。"
            "程序提供维度切换与详情展开。替换原图，全卡最多一张。",
            ComparisonParams,
            comparison,
        )
