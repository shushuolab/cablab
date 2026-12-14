"""Shared question contracts. Answers are native JSON, never encoded strings."""

import re
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .question_dialogue import QuestionDialogue

Answer = str | list[str] | dict[str, str]


class QuestionType(StrEnum):
    choice_single = "choice_single"
    true_false = "true_false"
    sequence = "sequence"
    locate_correct = "locate_correct"
    classification = "classification"


class QuestionTypePlan(BaseModel):
    suitable_types: list[QuestionType] = Field(
        min_length=1,
        max_length=5,
        description="All allowed types that directly and naturally assess this ONE target, best fit first. Exclude types requiring invented ordering, ambiguous categories, or additional targets. Do not default to single choice.",
    )


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ChoiceOption(StrictModel):
    label: str = Field(
        min_length=1,
        max_length=1,
        pattern=r"^[A-F]$",
        description="Unique choice label, normally A/B/C/D. The single-choice answer references this label.",
    )
    text: str = Field(
        min_length=1,
        max_length=1200,
        description="Chinese text of this answer option. Exactly one option must be correct.",
    )


class QuestionItem(StrictModel):
    id: str = Field(
        pattern=r"^[A-Za-z0-9_-]{1,40}$",
        description="Opaque ID unique within this list, used to link the answer to this item. Never encode correctness or display order in an ID.",
    )
    text: str = Field(
        min_length=1,
        max_length=1200,
        description="Chinese item text shown to the learner. Describe its content without answer cues or internal IDs.",
    )


class BaseContent(StrictModel):
    stem: str = Field(
        min_length=1,
        max_length=6000,
        description="Chinese task and necessary scenario. For interactive questions keep within 120 characters and put items/passage only in their dedicated lists. Never reveal the solution.",
    )
    dialogue: QuestionDialogue | None = Field(
        default=None,
        description="Optional fictional discussion providing the scenario for choice/judgment questions. Use null for prose and all three interactive question types. Participants must not reveal the answer.",
    )


class ChoiceContent(BaseContent):
    options: list[ChoiceOption] = Field(
        min_length=2,
        max_length=6,
        description="Single-choice options with unique labels and distinct plausible texts; normally four, exactly one correct.",
    )


class SequenceContent(BaseContent):
    items: list[QuestionItem] = Field(
        min_length=3,
        max_length=6,
        description="All steps the learner must arrange into one unique meaningful order. Each step must be used once. No ordinal numbers or ordering cues in the text.",
    )


class CorrectionContent(BaseContent):
    segments: list[QuestionItem] = Field(
        min_length=2,
        max_length=6,
        description="Sentences of one continuous passage in reading order. Exactly one sentence contains a factual or reasoning error; do not mark it.",
    )
    corrections: list[QuestionItem] = Field(
        min_length=3,
        max_length=4,
        description="Complete replacement sentences offered for every selected passage sentence. Exactly one repairs the erroneous claim while preserving its subject and scope. Do not provide editing instructions or a different true claim.",
    )


class ClassificationContent(BaseContent):
    items: list[QuestionItem] = Field(
        min_length=4,
        max_length=8,
        description="Distinct items to classify. Each item must have exactly one defensible category, without requiring text entry.",
    )
    categories: list[QuestionItem] = Field(
        min_length=2,
        max_length=4,
        description="Clearly defined, mutually exclusive categories. Multiple items may belong to one category. The answer references category IDs.",
    )


QuestionContent = ChoiceContent | SequenceContent | CorrectionContent | ClassificationContent | BaseContent
CONTENT_MODELS = {
    "choice_single": ChoiceContent,
    "true_false": BaseContent,
    "sequence": SequenceContent,
    "locate_correct": CorrectionContent,
    "classification": ClassificationContent,
}
INTERACTIVE_TYPES = frozenset({"sequence", "locate_correct", "classification"})
REFERENCE_TYPES = ("choice_single", "sequence", "locate_correct", "classification")


def validate_content(question_type: str, content: dict) -> BaseContent:
    if question_type not in CONTENT_MODELS:
        raise ValueError("不支持的题型")
    parsed = CONTENT_MODELS[question_type].model_validate(content)
    if question_type in INTERACTIVE_TYPES and parsed.dialogue is not None:
        raise ValueError("此题型使用正文形式")
    for name in ("options", "items", "segments", "corrections", "categories"):
        entries = getattr(parsed, name, None)
        if entries:
            ids = [getattr(item, "id", getattr(item, "label", None)) for item in entries]
            if len(set(ids)) != len(ids) or len({item.text.casefold() for item in entries}) != len(entries):
                raise ValueError("题目条目的标识和内容不能重复")
    return parsed


def normalize_answer(question_type: str, content: dict, answer: Answer | None) -> Answer:
    """Validate complete membership before grading; invalid answers are not mistakes."""
    if question_type == "choice_single":
        value = answer.strip().upper() if isinstance(answer, str) else ""
        if value not in {item["label"] for item in content.get("options", [])}:
            raise ValueError("请选择有效选项")
        return value
    if question_type == "true_false":
        if not isinstance(answer, str) or answer.strip().lower() not in {
            "true",
            "false",
        }:
            raise ValueError("请选择正确或错误")
        return answer.strip().lower()
    if question_type == "sequence":
        expected = {item["id"] for item in content["items"]}
        if not isinstance(answer, list) or len(answer) != len(expected) or set(answer) != expected:
            raise ValueError("请将全部步骤排列一次")
        return list(answer)
    if question_type == "locate_correct":
        if (
            not isinstance(answer, dict)
            or set(answer) != {"segment_id", "option_id"}
            or answer["segment_id"] not in {item["id"] for item in content["segments"]}
            or answer["option_id"] not in {item["id"] for item in content["corrections"]}
        ):
            raise ValueError("请选择句子和修正方式")
        return dict(answer)
    if question_type == "classification":
        if (
            not isinstance(answer, dict)
            or set(answer) != {item["id"] for item in content["items"]}
            or not set(answer.values()) <= {item["id"] for item in content["categories"]}
        ):
            raise ValueError("请为每个条目选择有效类别")
        return dict(answer)
    raise ValueError("不支持的题型")


class GeneratedQuestion(StrictModel):
    type: QuestionType = Field(
        description="Answer interaction selected for the required assessment target: choice_single, true_false, sequence, locate_correct or classification."
    )
    content: QuestionContent = Field(
        description="Public Chinese question content matching type. Contains the task and choices/items/passage/categories, never the answer or its explanation."
    )
    standard_answer: Answer = Field(
        description="Authoritative solution using labels/IDs from content: choice label; true/false string; ordered step IDs; erroneous segment and correction IDs; or complete item-to-category map."
    )
    explanation: str = Field(
        min_length=1,
        max_length=12000,
        description="Chinese explanation produced together with the question. Refer to actual item text rather than opaque IDs or choice letters, so presentation shuffling cannot change its meaning.",
    )

    @model_validator(mode="after")
    def validate_question(self):
        self.explanation = self.explanation.strip()
        if not self.explanation:
            raise ValueError("A question requires its completed explanation")
        content = self.content.model_dump(exclude_none=True)
        self.content = validate_content(self.type, content)
        self.standard_answer = normalize_answer(self.type, content, self.standard_answer)
        if self.type in INTERACTIVE_TYPES:
            if len(content["stem"]) > 120:
                raise ValueError(
                    "Keep the task stem within 120 characters; move the items/passage into their own lists"
                )
            repeated = [
                item["text"]
                for field in ("items", "segments")
                for item in content.get(field, [])
                if len(item["text"]) >= 8 and item["text"] in content["stem"]
            ]
            if len(repeated) >= 2:
                raise ValueError("Do not duplicate the item list or passage inside the stem")
        if self.explanation and self.type in INTERACTIVE_TYPES:
            text = " ".join(
                item["text"]
                for field in ("items", "segments", "corrections", "categories")
                for item in content.get(field, [])
            )
            for field in ("items", "segments", "corrections", "categories"):
                for item in content.get(field, []):
                    if item["id"] not in text and re.search(
                        r"(?<![A-Za-z0-9_-])" + re.escape(item["id"]) + r"(?![A-Za-z0-9_-])",
                        self.explanation,
                    ):
                        self.explanation = re.sub(
                            r"(?<![A-Za-z0-9_-])" + re.escape(item["id"]) + r"(?![A-Za-z0-9_-])",
                            lambda _, text=item["text"]: "「" + text + "」",
                            self.explanation,
                        )
        return self


class CorrectionAnswer(StrictModel):
    segment_id: str = Field(
        min_length=1,
        description="ID of the one erroneous sentence from content.segments.",
    )
    option_id: str = Field(
        min_length=1,
        description="ID of the one complete replacement sentence from content.corrections that repairs the selected sentence.",
    )


class ClassificationAssignment(StrictModel):
    item_id: str = Field(
        min_length=1,
        description="ID of an item from content.items. Include every item exactly once in the assignments list.",
    )
    category_id: str = Field(
        min_length=1,
        description="ID of this item's unique correct category from content.categories. Several items may reference the same category.",
    )


class QuestionGenerationOutput(StrictModel):
    """Closed generation wire objects; dynamic ID maps stay inside the application."""

    type: QuestionType = Field(
        description="Choose the allowed interaction best suited to the assessment target. The selected type determines both content and standard_answer shapes."
    )
    content: QuestionContent = Field(
        description="Public Chinese content for the selected type: options for choice_single; stem for true_false; items for sequence; segments and corrections for locate_correct; items and categories for classification. Never include the solution here."
    )
    standard_answer: str | list[str] | CorrectionAnswer | list[ClassificationAssignment] = Field(
        description="Solution matching type: choice_single uses one choice label; true_false uses the string true or false; sequence uses an array of all item IDs in correct order; locate_correct uses {segment_id, option_id}; classification uses an array of {item_id, category_id}, one per item. Arrays/objects must be native JSON, not encoded strings."
    )
    explanation: str = Field(
        min_length=1,
        max_length=12000,
        description="Nonempty Chinese rationale generated with the question. Ground it in the tested concept and supplied evidence. Refer to actual item/option text, never choice letters or opaque IDs, because presentation is randomized.",
    )

    def to_question(self) -> GeneratedQuestion:
        answer = self.standard_answer
        if self.type == "classification":
            if not isinstance(answer, list) or not all(isinstance(item, ClassificationAssignment) for item in answer):
                raise ValueError("Classification standard_answer must be an array of {item_id, category_id}")
            if len({item.item_id for item in answer}) != len(answer):
                raise ValueError("Each classification item must appear exactly once")
            answer = {item.item_id: item.category_id for item in answer}
        elif isinstance(answer, CorrectionAnswer):
            answer = answer.model_dump()
        return GeneratedQuestion.model_validate(
            {
                "type": self.type,
                "content": self.content.model_dump(exclude_none=True),
                "standard_answer": answer,
                "explanation": self.explanation,
            }
        )
