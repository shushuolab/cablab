"""受控知识图解协议：只允许内容和语义，不接受坐标、脚本或任意连线。"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

CARD_BRIEF_TARGET = 420
CARD_TOTAL_TARGET = 1400
CARD_BRIEF_MAX = 840
CARD_TOTAL_MAX = 2800

ShortLabel = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=24, pattern=r"^[^\r\n]+$")
]
Summary = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
Detail = Annotated[str, StringConstraints(strip_whitespace=True, max_length=180)]


class DiagramModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class DiagramItem(DiagramModel):
    label: ShortLabel
    summary: Summary
    detail: Detail = ""


class StepsParams(DiagramModel):
    title: ShortLabel
    steps: list[DiagramItem] = Field(min_length=2, max_length=6)


class DiagramGroup(DiagramModel):
    label: ShortLabel
    items: list[DiagramItem] = Field(min_length=1, max_length=5)


class GroupsParams(DiagramModel):
    title: ShortLabel
    groups: list[DiagramGroup] = Field(min_length=2, max_length=4)


class ComparisonValue(DiagramModel):
    summary: Summary
    detail: Detail = ""


class ComparisonObject(DiagramModel):
    label: ShortLabel
    values: list[ComparisonValue] = Field(min_length=2, max_length=4, description="与 dimensions 顺序对应")


class ComparisonParams(DiagramModel):
    title: ShortLabel
    dimensions: list[ShortLabel] = Field(min_length=2, max_length=4)
    objects: list[ComparisonObject] = Field(min_length=2, max_length=3)

    @model_validator(mode="after")
    def aligned_dimensions(self) -> "ComparisonParams":
        if len(set(self.dimensions)) != len(self.dimensions):
            raise ValueError("对比维度不可重复")
        if any(len(obj.values) != len(self.dimensions) for obj in self.objects):
            raise ValueError("每个对象的 values 必须与 dimensions 数量和顺序对应")
        return self


class StepsDiagram(StepsParams):
    kind: Literal["steps"] = "steps"


class GroupsDiagram(GroupsParams):
    kind: Literal["groups"] = "groups"


class ComparisonDiagram(ComparisonParams):
    kind: Literal["comparison"] = "comparison"


CardDiagram = Annotated[StepsDiagram | GroupsDiagram | ComparisonDiagram, Field(discriminator="kind")]


class CardOverviewParams(DiagramModel):
    one_liner: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    key_terms: list[ShortLabel] = Field(default_factory=list, max_length=4)
    explanation: Annotated[str, StringConstraints(strip_whitespace=True, max_length=160)] = Field(
        default="", description="可选的简短解释。图解已说明的内容不重复写；没有图解时可单独讲清知识点。"
    )
    key_reminder: Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)] = ""


def diagram_texts(diagram: CardDiagram | None, *, visible_only: bool = False) -> list[str]:
    """统一供字数预算、依据检查及家教上下文使用；不会漏掉折叠内容。"""
    if diagram is None:
        return []
    texts = [diagram.title]
    if isinstance(diagram, StepsDiagram):
        items = diagram.steps
    elif isinstance(diagram, GroupsDiagram):
        items = [item for group in diagram.groups for item in group.items]
        texts.extend(group.label for group in diagram.groups)
    else:
        texts.extend(diagram.dimensions)
        texts.extend(obj.label for obj in diagram.objects)
        items = [value for obj in diagram.objects for value in obj.values]
    for item in items:
        if isinstance(item, DiagramItem):
            texts.append(item.label)
        texts.append(item.summary)
        if not visible_only:
            texts.append(item.detail)
    return texts


def strip_legacy_diagram_icons(value):
    """兼容已保存的旧图解；只去除废弃图标字段，不改变其余内容或写入数据库。"""
    if isinstance(value, dict):
        return {key: strip_legacy_diagram_icons(item) for key, item in value.items() if key != "icon_id"}
    if isinstance(value, list):
        return [strip_legacy_diagram_icons(item) for item in value]
    return value


def card_text_lengths(
    one_liner: str, key_terms: list[str], explanation: str, key_reminder: str, diagram: CardDiagram | None
) -> tuple[int, int]:
    base = sum(map(len, [one_liner, *key_terms, explanation, key_reminder]))
    return (
        base + sum(map(len, diagram_texts(diagram, visible_only=True))),
        base + sum(map(len, diagram_texts(diagram))),
    )
