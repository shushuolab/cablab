"""导演面对的语义协议；像素、字号、幕ID和编辑版本由程序维护。"""

from typing import Literal, Self

from pydantic import Field, model_validator

from app.schemas.lesson_visual import Identifier, VisualParams


class NoSceneParams(VisualParams):
    """操作当前任务，无需重复提交程序已经持有的ID或版本。"""


class SceneBrief(VisualParams):
    end_beat_id: Identifier = Field(description="本幕末段ID。起段由程序接续上一幕，末幕必须覆盖本节最后一段。")
    visual_goal: str = Field(
        min_length=5, max_length=240, description="本幕解释的具体问题或关系，以及采用的情境/示意。"
    )


class PlanScenes(VisualParams):
    scenes: list[SceneBrief] = Field(
        min_length=1,
        max_length=8,
        description="按讲稿顺序规划少量分镜；通常每幕45—90秒。程序检查连续完整覆盖并分配幕ID。",
    )


class TeachingObject(VisualParams):
    object_id: Identifier = Field(description="本幕稳定对象ID，连接、强调及相对位置引用它。")
    kind: Literal["illustration", "text", "shape", "connector", "emphasis"] = Field(
        description="素材、文字、简单图形、连接箭头、圈画。只填对应类型需要的字段。"
    )
    cue_id: Identifier = Field(description="从当前幕给出的合法cue_id选择出场句首；动作时长和单手排队由程序安排。")
    text: str | None = Field(
        default=None, min_length=1, max_length=100, description="text必填：准确的短标签，优先16字以内；不抄整段旁白。"
    )
    asset_id: Identifier | None = Field(
        default=None, description="illustration必填：已成功生成的素材ID，移动或复用无需重新生图。"
    )
    shape: Literal["rect", "ellipse", "line", "curve"] | None = Field(
        default=None, description="shape必填：Rough.js矩形、椭圆、线或定性趋势曲线；复杂道具用素材。"
    )
    trend: Literal["rise", "fall", "flat", "spike"] = Field(
        default="rise", description="仅curve使用：上升、下降、平稳、尖峰；只表达原文趋势，不虚构精确数据。"
    )
    source_id: Identifier | None = Field(default=None, description="connector必填：起点实体ID，端点位置由程序计算。")
    target_id: Identifier | None = Field(default=None, description="connector/emphasis必填：终点或强调目标实体ID。")
    meaning: str | None = Field(
        default=None, max_length=120, description="connector必填：原文支持的关系含义，不作为文字显示。"
    )
    mark: Literal["circle", "underline"] = Field(default="circle", description="emphasis使用：圈出或下划线。")
    position: Literal["auto", "left", "right", "above", "below", "inside"] = Field(
        default="auto",
        description="布局偏好：未指定relative_to时表示画面区域；指定后表示相对位置。拥挤时程序可自动折行/分栏，保留引用、文字及inside内部归属。",
    )
    relative_to: Identifier | None = Field(
        default=None, description="布局参照实体ID，通常省略；例如标签在人物右侧。相对位置不得循环。"
    )
    importance: Literal["key", "normal", "note"] = Field(
        default="normal", description="文字层级：重点、普通、补充。程序决定字号、测字、换行与宽高，无需填写像素。"
    )
    color: Literal["ink", "blue", "red", "gold"] = Field(
        default="ink", description="统一笔色，强调时少量使用蓝/红/金。"
    )
    hand: bool = Field(default=True, description="关键动作显示执笔手，非重点可以关闭。")
    depends_on: list[Identifier] = Field(
        default_factory=list,
        max_length=12,
        description="仅必要教学前置的对象ID，通常省略；可引用已定义的连接线或强调。不是手部排队，不得循环。",
    )

    @model_validator(mode="after")
    def type_fields(self) -> Self:
        required = {
            "illustration": ["asset_id"],
            "text": ["text"],
            "shape": ["shape"],
            "connector": ["source_id", "target_id", "meaning"],
            "emphasis": ["target_id"],
        }
        if missing := [key for key in required[self.kind] if not (getattr(self, key) or "").strip()]:
            raise ValueError(f"{self.object_id}的{self.kind}对象缺少{missing}")
        supplied = {
            k
            for k in ["text", "asset_id", "shape", "source_id", "target_id", "meaning"]
            if getattr(self, k) is not None
        }
        if extra := supplied - set(required[self.kind]):
            raise ValueError(f"{self.object_id}的{self.kind}对象不使用字段{sorted(extra)}")
        if self.position == "inside" and (self.kind != "text" or not self.relative_to):
            raise ValueError("inside仅用于有relative_to的内部文字标签")
        return self


class DesignScene(VisualParams):
    objects: list[TeachingObject] = Field(
        min_length=1,
        max_length=24,
        description="当前幕的教学对象，按教学顺序提交。程序安排图层。位置用区域或相对关系描述；文字尺寸由程序计算。",
    )
    pacing_note: str = Field(default="", max_length=300, description="仅在较长停留有明确教学用途时说明。")

    @model_validator(mode="after")
    def references(self) -> Self:
        ids = [obj.object_id for obj in self.objects]
        if len(ids) != len(set(ids)):
            raise ValueError("object_id不能重复")
        drawable = {obj.object_id for obj in self.objects if obj.kind in {"illustration", "text", "shape"}}
        for obj in self.objects:
            if obj.object_id in obj.depends_on or set(obj.depends_on) - set(ids):
                raise ValueError(f"{obj.object_id}的出场依赖无效；有效对象ID={ids}")
            refs = []
            if obj.relative_to:
                refs.append(obj.relative_to)
            if obj.kind == "connector":
                refs.extend([obj.source_id, obj.target_id])
                if obj.source_id == obj.target_id:
                    raise ValueError(f"{obj.object_id}的连接起终点不能相同")
            elif obj.kind == "emphasis":
                refs.append(obj.target_id)
            if obj.object_id in refs or set(refs) - drawable:
                raise ValueError(f"{obj.object_id}引用无效；有效实体ID={sorted(drawable)}")
        return self


class PatchCurrentScene(VisualParams):
    replace_objects: list[TeachingObject] = Field(
        default_factory=list,
        max_length=20,
        description="只提交需要新增或替换的完整对象，保留object_id；其他对象和素材复用。",
    )
    remove_ids: list[Identifier] = Field(
        default_factory=list, max_length=20, description="需要删除的对象ID，同时修正引用。"
    )
    pacing_note: str | None = Field(default=None, max_length=300, description="修改停留理由；省略保留。")

    @model_validator(mode="after")
    def edits(self) -> Self:
        ids = [obj.object_id for obj in self.replace_objects]
        if len(ids) != len(set(ids)) or set(ids) & set(self.remove_ids):
            raise ValueError("不能重复替换或同时替换并删除同一对象")
        if not ids and not self.remove_ids and self.pacing_note is None:
            raise ValueError("必须提交实际修改")
        return self
