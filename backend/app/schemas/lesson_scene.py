"""导演只描述教学对象；几何、字体、笔触和真实时间由编译器负责。"""

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from app.schemas.lesson_visual import Identifier, VisualParams


class Box(VisualParams):
    x: float = Field(ge=24, le=1256, description="1280×720画布上的左边缘，单位像素，保留24像素外边距。")
    y: float = Field(ge=24, le=696, description="画布上的上边缘，单位像素。")
    width: float = Field(
        ge=1, le=1232, description="可用宽度；文字自动换行。细线可用小尺寸，不把线条宽度当作文字最小尺寸。"
    )
    height: float = Field(
        ge=1, le=672, description="可用高度；细线可以很薄。文字按实际字形和行距测量，放不下时返回所需尺寸。"
    )

    @model_validator(mode="after")
    def fits(self) -> Self:
        if self.x + self.width > 1256 or self.y + self.height > 696:
            raise ValueError("对象超出1280×720画布的24像素安全边距，请调整box")
        return self


class Point(VisualParams):
    x: float = Field(ge=0, le=1, description="对象box内的横向比例，0为左侧，1为右侧。")
    y: float = Field(ge=0, le=1, description="对象box内的纵向比例，0为顶部，1为底部。")


class Element(VisualParams):
    object_id: Identifier = Field(description="本幕唯一且稳定的对象ID；修改对象时保留，依赖和连接线引用它。")
    name: str = Field(min_length=1, max_length=80, description="对象的简短中文用途说明，不会作为画面文字显示。")
    cue_id: Identifier = Field(
        description="选择上下文中真实存在且属于本幕的cue_id；对应句首开始出现，不是完成期限。不要填写秒数。"
    )
    depends_on: list[Identifier] = Field(
        default_factory=list,
        max_length=12,
        description="必须先出现的本幕object_id；通常省略。只表达教学前置关系，单手排队由程序处理，不得形成循环。",
    )
    hand: bool = Field(default=True, description="是否显示执笔手。重点素材、文字和线条可开启；非重点内容可关闭。")
    color: Literal["ink", "blue", "red", "gold"] = Field(
        default="ink", description="统一笔色；默认黑色，强调时少量用色。"
    )


class Illustration(Element):
    kind: Literal["illustration"]
    asset_id: Identifier = Field(
        description="generate_assets已成功返回的素材ID。修改位置或时序时复用，不能填URL或虚构ID。"
    )
    box: Box = Field(description="素材在本幕的位置和最大尺寸；保持素材比例完整放入，不拉伸或裁掉人物。")


class Writing(Element):
    kind: Literal["text"]
    label_for: Identifier | None = Field(
        default=None,
        description="此标签所属的素材或图形object_id。仅确实属于同一对象时填写，允许标签置于其内部；仍可独立出场。",
    )
    text: str = Field(
        min_length=1, max_length=120, description="准确显示的短标签或结论。中文为主，保留必要英文、代码和数字。"
    )
    box: Box = Field(
        description="文字可用区域。中文每字约占一个字号宽度，英文也会占宽；建议每行高度留字号的1.5倍，多行相应增加。x+width≤1256、y+height≤696；放不下应缩短标签或分幕，勿贴底边堆字。"
    )
    font_size: int = Field(default=38, ge=26, le=64, description="手写字体字号，默认38。不得通过缩成小字堆放整段讲稿。")
    protected_terms: list[str] = Field(default_factory=list)


class Diagram(Element):
    kind: Literal["shape"]
    shape: Literal["rect", "ellipse", "line", "curve"] = Field(
        description="程序以统一Rough.js风格绘制的简单几何。复杂人物使用素材。"
    )
    box: Box
    points: list[Point] = Field(
        default_factory=list, max_length=24, description="仅curve使用，至少三个box内比例点；其他形状省略。"
    )
    filled: bool = Field(default=False, description="是否添加少量手绘排线填充；避免用大量填色卡框代替教学图示。")

    @model_validator(mode="after")
    def curve_points(self) -> Self:
        if self.shape == "curve" and len(self.points) < 3:
            raise ValueError("curve的points至少需要三个点")
        if self.shape != "curve" and self.points:
            raise ValueError("只有curve使用points，其余形状由box确定")
        return self


class Connector(Element):
    kind: Literal["connector"]
    source_id: Identifier = Field(
        description="箭头起点的本幕对象ID；不得引用连接线或强调标记。端点由程序按对象边界计算。"
    )
    target_id: Identifier = Field(description="箭头终点的本幕对象ID；不得与起点相同。无需手算坐标或额外添加端点依赖。")
    meaning: str = Field(
        min_length=1, max_length=120, description="箭头表达的关系，不直接显示。必须符合讲稿，空间相邻不自动意味着因果。"
    )
    route: list[tuple[float, float]] = Field(default_factory=list, max_length=40)


class Emphasis(Element):
    kind: Literal["emphasis"]
    target_id: Identifier = Field(description="被强调的本幕素材、文字或图形ID；必须已经出现。程序按它的边界圈画。")
    mark: Literal["circle", "underline"] = Field(
        description="circle圈出对象，underline给文字或对象加下划线。使用有压感的笔触。"
    )


SceneElement = Annotated[Illustration | Writing | Diagram | Connector | Emphasis, Field(discriminator="kind")]


class ComposeScene(VisualParams):
    director_protocol: int = Field(default=2, ge=2, le=3)
    layout_metadata: dict = Field(default_factory=dict)
    scene_id: Identifier = Field(description="稳定的幕ID；重新提交同一ID会替换该幕，复用已有素材。")
    section_id: Identifier = Field(description="当前被分配小节的ID，不得修改其他小节。")
    start_beat_id: Identifier = Field(description="本幕覆盖的首段ID；按讲稿顺序连续覆盖，每段只属于一幕。")
    end_beat_id: Identifier = Field(description="本幕覆盖的末段ID，可与首段相同；秒数由真实语音决定。")
    visual_goal: str = Field(
        min_length=5, max_length=300, description="这幕具体帮助理解的问题、过程或关系；不是画面标题。"
    )
    objects: list[SceneElement] = Field(
        min_length=1, max_length=24, description="按期望图层顺序提交的教学对象。标签独立，人物内部细节不拆碎。"
    )
    pacing_note: str = Field(
        default="", max_length=500, description="仅在较长静止有明确教学用途时说明；不靠重复动作填满时长。"
    )

    @model_validator(mode="after")
    def references(self) -> Self:
        ids = [obj.object_id for obj in self.objects]
        if len(set(ids)) != len(ids):
            raise ValueError("object_id不能重复")
        drawable = {obj.object_id for obj in self.objects if obj.kind in {"text", "shape", "illustration"}}
        for obj in self.objects:
            if (
                isinstance(obj, Writing)
                and obj.label_for
                and (obj.label_for not in drawable or obj.label_for == obj.object_id)
            ):
                raise ValueError(f"{obj.object_id}的label_for必须引用其他素材、图形或文字对象")
            if unknown := set(obj.depends_on) - set(ids):
                raise ValueError(f"{obj.object_id}依赖未知对象{sorted(unknown)}；有效ID={ids}")
            if obj.object_id in obj.depends_on:
                raise ValueError(f"{obj.object_id}不能依赖自身")
            refs = (
                [obj.source_id, obj.target_id]
                if isinstance(obj, Connector)
                else [obj.target_id]
                if isinstance(obj, Emphasis)
                else []
            )
            if set(refs) - drawable or (isinstance(obj, Connector) and obj.source_id == obj.target_id):
                raise ValueError(f"{obj.object_id}的端点/强调目标无效；可引用素材、文字或图形={sorted(drawable)}")
        return self


class AssetRequest(VisualParams):
    asset_id: Identifier = Field(description="本课内稳定的素材ID。相同ID和描述重复申请会复用；改画时使用新ID。")
    subject: str = Field(
        min_length=12,
        max_length=1600,
        description="需要生成的完整教学素材：主体、动作、表情、必要道具和观看角度。一起出现的内容合为一个素材；不写字幕、布局代码或整幅教学图。",
    )


class GenerateAssets(VisualParams):
    assets: list[AssetRequest] = Field(
        min_length=1,
        max_length=4,
        description="本幕或相邻幕需要的少量素材。程序限制并发并复用已完成结果；无需重复申请背景和标签。",
    )

    @model_validator(mode="after")
    def distinct(self) -> Self:
        if len({asset.asset_id for asset in self.assets}) != len(self.assets):
            raise ValueError("一次申请的asset_id不能重复")
        return self


class InspectScene(VisualParams):
    scene_id: Identifier = Field(description="要读取完整对象计划和实际预览的本小节幕ID；续跑或局部排查时使用。")


class PatchScene(VisualParams):
    scene_id: Identifier = Field(description="要修改的本小节幕ID。")
    revision: str = Field(description="最近compose_scene/inspect_scene/patch_scene返回的revision，避免覆盖过期版本。")
    replace_objects: list[SceneElement] = Field(
        default_factory=list,
        max_length=24,
        description="只提交需要新增或替换的完整对象，保留object_id。其他对象与素材不变；文字不要混成SVG。",
    )
    remove_ids: list[Identifier] = Field(
        default_factory=list,
        max_length=24,
        description="要删除的对象ID；同时修正对它的引用，不能遗留悬空连接线或依赖。",
    )
    pacing_note: str | None = Field(default=None, max_length=500, description="需要修改停留说明时填写；省略保留原值。")

    @model_validator(mode="after")
    def no_conflicting_edits(self) -> Self:
        ids = [obj.object_id for obj in self.replace_objects]
        if len(set(ids)) != len(ids) or set(ids) & set(self.remove_ids):
            raise ValueError("替换对象ID不能重复，也不能同时删除同一对象")
        if not ids and not self.remove_ids and self.pacing_note is None:
            raise ValueError("patch_scene必须包含实际修改")
        return self
