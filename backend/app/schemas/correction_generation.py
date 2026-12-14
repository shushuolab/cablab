"""定位纠错专用生成格式。展开后沿用已有的交付、审题和判分结构。"""

import re
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field

from app.ai_protocol.question import GeneratedQuestion, StrictModel

CHANGE_VALUES = {"增加", "不变", "减少"}
SCENARIO_COUNT = 3


class CorrectionDraftError(ValueError):
    """结构可解析，但无法形成有效修正句。"""


class CorrectionQualityIssues(list[str]):
    """定位纠错的结构缺陷或有充分资料依据的编题错误，修复耗尽时可改型。"""


ResultToken = Annotated[str, Field(min_length=1, max_length=24)]
FactSentence = Annotated[str, Field(min_length=1, max_length=200)]


class CorrectionScenario(StrictModel):
    condition: FactSentence = Field(description="One concrete observation or input condition for this case.")
    outcome: ResultToken = Field(
        description="The true result of this exact observation: plain decimal number, 增加/不变/减少, or existing object name."
    )
    reason: str | None = Field(
        max_length=100, description="Brief calculation or explanation of this observation, or null."
    )


class CorrectionDraft(StrictModel):
    stem: str = Field(min_length=1, max_length=120, description="Short Chinese task. Do not identify the error.")
    facts_before: list[FactSentence] = Field(
        max_length=4,
        description="True shared facts before the variable observation and result. Use at most four facts across both lists. Empty is allowed.",
    )
    facts_after: list[FactSentence] = Field(
        max_length=4,
        description="Remaining true input facts after the result, in reading order. May be empty.",
    )
    result_label: str = Field(
        min_length=2,
        max_length=14,
        pattern=r"^[一-鿿]+$",
        description="Short Chinese noun phrase naming the measurement or selected object. No case data, object names or verdict.",
    )
    result_type: Literal["quantity", "change", "object"] = Field(description="One result type for all three cases.")
    unit: str = Field(
        max_length=8,
        pattern=r"^[^{}。！？；：，、\s]*$",
        description="Shared numeric unit only, e.g. 行 or 厘米. Use an empty string for no unit, change or object.",
    )
    baseline: FactSentence | None = Field(
        description="For change, the shared reference setting used in all three comparisons. For other results use null."
    )
    scenarios: list[CorrectionScenario] = Field(
        min_length=SCENARIO_COUNT,
        max_length=SCENARIO_COUNT,
        description="Three alternative values of the same case condition. Each yields a different unambiguous true outcome of the same rule.",
    )

    def display_values(self) -> list[str]:
        values = [scenario.outcome for scenario in self.scenarios]
        if self.result_type == "change":
            if not self.baseline or not self.baseline.strip():
                raise CorrectionDraftError("变化题须提供明确的共同比较基准。")
            if set(values) != CHANGE_VALUES:
                raise CorrectionDraftError("变化题的三个情境须分别得出增加、不变和减少。")
            return values
        if self.result_type == "object":
            facts = " ".join([*self.facts_before, *self.facts_after])
            if len({name.casefold() for name in values}) != SCENARIO_COUNT:
                raise CorrectionDraftError("请使用三个不同的对象名称。")
            if any(len(name) > 8 or not re.fullmatch(r"[\w·-]+", name) or name not in facts for name in values):
                raise CorrectionDraftError("请在共用事实中引入三个对象，并使用相应的简短名称。")
            return values
        if any(not re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", value) for value in values):
            raise CorrectionDraftError("数量题须给出三个纯数字，单位应单独填写。")
        numbers = [Decimal(value) for value in values]
        if len(set(numbers)) != SCENARIO_COUNT:
            raise CorrectionDraftError("数量题的三个结果不能数值相等。")
        return [format(number.normalize(), "f") + self.unit for number in numbers]


class CorrectionGenerationOutput(StrictModel):
    type: Literal["locate_correct"] = Field(description="The selected interaction.")
    content: CorrectionDraft = Field(description="Shared facts, one result label and three alternative observations.")
    explanation: str = Field(
        min_length=1, max_length=300, description="Short Chinese explanation of the common rule. True for all cases."
    )

    def to_question(self, scenario_index: int, mistake_index: int) -> GeneratedQuestion:
        draft = self.content
        values = draft.display_values()
        if len({scenario.condition.casefold() for scenario in draft.scenarios}) != SCENARIO_COUNT:
            raise CorrectionDraftError("三个情境须提供不同的具体条件。")
        selected = draft.scenarios[scenario_index]
        statements = [f"{draft.result_label}：{value}。" for value in values]
        mistaken = statements[mistake_index]
        before = [*draft.facts_before]
        if draft.result_type == "change":
            before.append(f"比较基准：{draft.baseline}")
        sentences = [*before, selected.condition, mistaken, *draft.facts_after]
        segments = [{"id": f"s{index}", "text": sentence} for index, sentence in enumerate(sentences, 1)]
        # 稳定的顺序使盲审得不到作者对正确项的顺序偏好；交付前仍沿用原有洗牌。
        ordered = sorted(statements)
        repairs = [{"id": f"c{index}", "text": statement} for index, statement in enumerate(ordered, 1)]
        return GeneratedQuestion.model_validate(
            {
                "type": self.type,
                "content": {"stem": draft.stem, "segments": segments, "corrections": repairs},
                "standard_answer": {
                    "segment_id": segments[len(before) + 1]["id"],
                    "option_id": repairs[ordered.index(statements[scenario_index])]["id"],
                },
                "explanation": self.explanation + (selected.reason or ""),
            }
        )
