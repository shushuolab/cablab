"""预约图解的受控工具协议；文稿是唯一的解说来源。"""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

PresentationMode = Literal["audio", "illustrated"]
Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,63}$")]


class VisualParams(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReadLessonParams(VisualParams):
    section_id: str | None = None


class MakeSceneParams(VisualParams):
    scene_id: Identifier
    section_id: Identifier
    start_beat_id: Identifier
    end_beat_id: Identifier
    visual_goal: str = Field(min_length=5, max_length=300)
    image_prompt: str | None = Field(
        default=None,
        min_length=20,
        max_length=5000,
        description="新幕需要图片prompt；已有幕省略以复用原图，只调整覆盖段落或解释目标",
    )
    active: bool = True


class InspectSceneParams(VisualParams):
    scene_id: Identifier
    page: int = Field(default=0, ge=0)
    candidate_ids: list[str] = Field(default_factory=list, max_length=30)


class VisualGroup(VisualParams):
    group_id: Identifier
    name: str = Field(min_length=1, max_length=80)
    candidate_ids: list[Annotated[str, Field(pattern=r"^c[1-9][0-9]*$")]] = Field(min_length=1, max_length=500)
    kind: Literal["line_art", "text", "filled"]


class VisualCue(VisualParams):
    beat_id: Identifier
    quote: str = Field(min_length=1, max_length=300)
    occurrence: int = Field(default=1, ge=1, le=20)


class VisualStep(VisualParams):
    step_id: Identifier
    group_id: Identifier
    cue: VisualCue
    depends_on: list[Identifier] = Field(default_factory=list, max_length=30)
    effect: Literal["fade", "wipe", "draw"]
    direction: Literal["left_to_right", "top_to_bottom"] = "left_to_right"
    hand: bool = False
    duration_seconds: float | None = Field(
        default=None,
        ge=0.35,
        le=8,
        description="可省略，由程序安排自然时长；填写时仅作为偏好，程序可为语音对齐和依赖关系适度缩短",
    )


class VisualRelation(VisualParams):
    source_group: Identifier
    target_group: Identifier
    connector_group: Identifier | None = None
    meaning: str = Field(min_length=1, max_length=100)


class SetAnimationParams(VisualParams):
    scene_id: Identifier
    image_revision: str
    groups: list[VisualGroup] = Field(min_length=1, max_length=30)
    steps: list[VisualStep] = Field(min_length=1, max_length=30)
    relations: list[VisualRelation] = Field(default_factory=list, max_length=30)
    ordering_reason: str = Field(min_length=5, max_length=600)
    pacing_note: str = Field(default="", max_length=800)

    @model_validator(mode="after")
    def unique_references(self):
        for values, name in [
            ([g.group_id for g in self.groups], "group_id"),
            ([s.step_id for s in self.steps], "step_id"),
            ([s.group_id for s in self.steps], "步骤的 group_id"),
            ([c for g in self.groups for c in g.candidate_ids], "候选归属"),
        ]:
            if len(values) != len(set(values)):
                raise ValueError(f"{name} 不能重复")
        return self


class PreviewSceneParams(VisualParams):
    scene_id: Identifier


class SvgSemanticRegion(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    kind: Literal["line_art", "text", "filled"]
    uncertainty: str = Field(default="", max_length=300)

    model_config = ConfigDict(extra="forbid")


class SvgSemanticMap(BaseModel):
    """候选到区域的函数映射，从协议上保证一条曲线只有一个归属。"""

    regions: dict[str, SvgSemanticRegion] = Field(min_length=2, max_length=24)
    assignments: dict[str, str] = Field(min_length=1)
    notes: list[str] = Field(default_factory=list, max_length=8)

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def valid_region_references(self) -> Self:
        if unknown := set(self.assignments.values()) - set(self.regions):
            raise ValueError(f"引用不存在的语义区域: {unknown}")
        if len(set(self.assignments.values())) < 2:
            raise ValueError("至少需要两个具有真实候选的语义区域")
        return self
