"""v3 教学结构：导演表达分组与关系，编译器决定像素布局。"""

import json
from typing import Annotated, Literal, Self

from pydantic import AliasChoices, Field, model_validator

from app.schemas.lesson_scene_design import DesignScene, SceneBrief, TeachingObject
from app.schemas.lesson_visual import Identifier, VisualParams

_ARRAY_FIELDS = {
    "objects",
    "groups",
    "replace_objects",
    "replace_groups",
    "scenes",
    "issues",
    "relation_checks",
    "children",
    "object_ids",
    "depends_on",
    "protected_terms",
    "remove_ids",
    "remove_group_ids",
}
_OBJECT_ARRAYS = {
    "objects": "object_id",
    "replace_objects": "object_id",
    "groups": "group_id",
    "replace_groups": "group_id",
    "scenes": "end_beat_id",
    "issues": "category",
    "relation_checks": "object_id",
}


def decode_tool_arrays(value):
    """兼容供应商把结构数组再次JSON编码的传输形式；不解析文字、不推断或修补语义。"""
    if not isinstance(value, dict):
        return value
    result = {}
    for key, item in value.items():
        if key in _ARRAY_FIELDS and isinstance(item, str) and item.strip().startswith("["):
            try:
                decoded = json.loads(item)
                if isinstance(decoded, list):
                    item = decoded
            except json.JSONDecodeError:
                pass
        if key in _OBJECT_ARRAYS and isinstance(item, dict) and _OBJECT_ARRAYS[key] in item:
            item = [item]
        if key in _ARRAY_FIELDS and isinstance(item, list):
            normalized = []
            for entry in item:
                if key in _OBJECT_ARRAYS and isinstance(entry, str) and entry.strip().startswith("{"):
                    try:
                        decoded = json.loads(entry)
                        if isinstance(decoded, dict):
                            entry = decoded
                    except json.JSONDecodeError:
                        pass
                normalized.append(decode_tool_arrays(entry))
            item = normalized
        result[key] = item
    return result


class StructuredToolParams(VisualParams):
    @model_validator(mode="before")
    @classmethod
    def transport_arrays(cls, value):
        return decode_tool_arrays(value)


class StructuredObject(StructuredToolParams):
    object_id: Identifier = Field(description="稳定对象ID，字段名为object_id；标签和连线引用它。")
    kind: Literal["illustration", "text", "shape", "connector", "emphasis"]
    cue_id: Identifier
    text: str | None = Field(default=None, min_length=1, max_length=100)
    asset_id: Identifier | None = None
    shape: Literal["rect", "ellipse", "line", "curve"] | None = None
    trend: Literal["rise", "fall", "flat", "spike"] = "rise"
    source_id: Identifier | None = None
    target_id: Identifier | None = None
    meaning: str | None = Field(default=None, min_length=1, max_length=120)
    mark: Literal["circle", "underline"] = "circle"
    importance: Literal["key", "normal", "note"] = "normal"
    color: Literal["ink", "blue", "red", "gold"] = "ink"
    hand: bool = True
    depends_on: list[Identifier] = Field(default_factory=list, max_length=12)
    label_for: Identifier | None = Field(default=None, description="标签所属主体；随主体整体布局，不放入children。")
    placement: Literal["inside", "above", "below"] = "below"
    protected_terms: list[str] = Field(default_factory=list, max_length=12, description="长标签中不可断开的完整词组。")

    def teaching_object(self) -> TeachingObject:
        data = self.model_dump(exclude={"label_for", "placement", "protected_terms"})
        if self.label_for:
            data.update(relative_to=self.label_for, position=self.placement)
        return TeachingObject.model_validate(data)

    @model_validator(mode="after")
    def fields_for_kind(self) -> Self:
        self.teaching_object()
        if (self.label_for or self.protected_terms) and self.kind != "text":
            raise ValueError("只有文字可以指定标签归属和不可拆词组")
        if any(not term.strip() or term not in (self.text or "") for term in self.protected_terms):
            raise ValueError("protected_terms必须是文字中实际出现的非空词组")
        return self

    @classmethod
    def __get_pydantic_json_schema__(cls, core_schema, handler):
        schema = handler.resolve_ref_schema(handler(core_schema))
        kinds = cls.model_fields["kind"].annotation.__args__
        if len(kinds) == 1:
            required = {
                "illustration": {"asset_id"},
                "text": {"text"},
                "shape": {"shape"},
                "connector": {"source_id", "target_id", "meaning"},
                "emphasis": {"target_id"},
            }[kinds[0]]
            common = {"object_id", "kind", "cue_id", "color", "hand", "depends_on"}
            optional = {
                "illustration": set(),
                "text": {"label_for", "placement", "importance", "protected_terms"},
                "shape": {"trend"},
                "connector": set(),
                "emphasis": {"mark"},
            }[kinds[0]]
            schema["properties"] = {
                key: value for key, value in schema["properties"].items() if key in common | required | optional
            }
            schema["required"] = list(dict.fromkeys([*schema.get("required", []), *sorted(required)]))
        return schema


class StructureIllustration(StructuredObject):
    kind: Literal["illustration"]


class StructureText(StructuredObject):
    kind: Literal["text"]


class StructureShape(StructuredObject):
    kind: Literal["shape"]


class StructureConnector(StructuredObject):
    kind: Literal["connector"]


class StructureEmphasis(StructuredObject):
    kind: Literal["emphasis"]


SceneObject = Annotated[
    StructureIllustration | StructureText | StructureShape | StructureConnector | StructureEmphasis,
    Field(discriminator="kind"),
]


class TeachingGroup(StructuredToolParams):
    group_id: Identifier = Field(description="稳定分组ID，字段名为group_id。")
    layout: Literal["row", "column", "grid", "flow", "hub", "cycle"]
    children: list[Identifier] = Field(
        min_length=1,
        max_length=20,
        description="有序的子组或无label_for的text/shape/illustration主体ID；不含标签、标题、connector或emphasis。hub首项为中心。",
    )
    title_id: Identifier | None = Field(default=None, description="本组标题的文字对象ID，不重复放入children。")


class StructuredScene(StructuredToolParams):
    objects: list[SceneObject] = Field(min_length=1, max_length=24)
    groups: list[TeachingGroup] = Field(min_length=1, max_length=16)
    root_group_id: Identifier
    pacing_note: str = Field(default="", max_length=300)

    @model_validator(mode="after")
    def structure(self) -> Self:
        DesignScene(objects=[obj.teaching_object() for obj in self.objects], pacing_note=self.pacing_note)
        objects = {obj.object_id: obj for obj in self.objects}
        groups = {group.group_id: group for group in self.groups}
        if len(groups) != len(self.groups) or set(objects) & set(groups):
            raise ValueError("组ID不能重复，也不能与对象ID相同")
        if self.root_group_id not in groups:
            raise ValueError("root_group_id必须引用本幕的组")
        drawable = {key for key, obj in objects.items() if obj.kind in {"text", "shape", "illustration"}}
        labels = {key for key, obj in objects.items() if obj.label_for}
        for key in labels:
            owner = objects[key].label_for
            if owner not in drawable - labels:
                raise ValueError(f"标签{key}必须直接归属非标签主体")
        visited: set[str] = set()

        def visit(key: str, depth: int) -> None:
            if depth > 6 or key in visited:
                raise ValueError(f"分组过深、循环或重复归属：{key}")
            visited.add(key)
            if key in groups:
                group = groups[key]
                if group.title_id:
                    title = objects.get(group.title_id)
                    if not title or title.kind != "text" or title.label_for:
                        raise ValueError(f"组{key}的标题必须是独立文字")
                    visit(group.title_id, depth + 1)
                for child in group.children:
                    visit(child, depth + 1)
            elif key not in drawable - labels:
                if key in objects:
                    raise ValueError(
                        f"{key}是标签、连接或强调，不属于普通排版；从children移除，改由label_for/source_id/target_id引用主体。"
                    )
                raise ValueError(f"组引用未知主体或子组：{key}")

        visit(self.root_group_id, 0)
        if missing := (set(groups) | (drawable - labels)) - visited:
            raise ValueError(f"所有组和主体必须具有唯一归属，遗漏：{sorted(missing)}")
        for group in self.groups:
            if group.layout != "flow" or len(group.children) < 3 or any(key in groups for key in group.children):
                continue
            members = set(group.children)
            edges = {
                (obj.source_id, obj.target_id)
                for obj in self.objects
                if obj.kind == "connector" and obj.source_id in members and obj.target_id in members
            }
            # 仅验证完整、无分支的线性链；反馈、汇聚、双向和局部连接不推断教学顺序。
            incoming = {key: sum(target == key for _, target in edges) for key in members}
            outgoing = {key: sum(source == key for source, _ in edges) for key in members}
            starts = [key for key in group.children if incoming[key] == 0]
            if len(edges) != len(members) - 1 or len(starts) != 1 or max([*incoming.values(), *outgoing.values()]) > 1:
                continue
            chain = [starts[0]]
            while following := next((target for source, target in edges if source == chain[-1]), None):
                if following in chain:
                    break
                chain.append(following)
            if len(chain) == len(members) and chain != group.children:
                raise ValueError(
                    f"流程组{group.group_id}的有序children与声明的线性连接矛盾；连接顺序为{chain}。保留正确关系并修正children顺序。"
                )
        return self


class PatchStructuredScene(StructuredToolParams):
    visual_goal: str | None = Field(
        default=None,
        min_length=5,
        max_length=240,
        description="局部澄清本幕教学目标；保留原文范围，不新增事实。更改目标也计一次内容修复并重新复核。",
    )
    replace_objects: list[SceneObject] = Field(
        default_factory=list,
        max_length=24,
        validation_alias=AliasChoices("objects", "replace_objects"),
        description="本次新增或替换的对象数组；保留ID，未修改省略。同句连接线按本次数组的相对顺序出场。",
    )
    remove_ids: list[Identifier] = Field(default_factory=list, max_length=24)
    replace_groups: list[TeachingGroup] = Field(
        default_factory=list,
        max_length=16,
        validation_alias=AliasChoices("groups", "replace_groups"),
        description="本次新增或替换的完整分组数组；未修改的组省略。",
    )
    remove_group_ids: list[Identifier] = Field(default_factory=list, max_length=16)
    root_group_id: Identifier | None = None
    pacing_note: str | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def edits(self) -> Self:
        for replacements, removed, attr in [
            (self.replace_objects, self.remove_ids, "object_id"),
            (self.replace_groups, self.remove_group_ids, "group_id"),
        ]:
            ids = [getattr(item, attr) for item in replacements]
            if len(ids) != len(set(ids)) or set(ids) & set(removed) or len(removed) != len(set(removed)):
                raise ValueError("不能重复修改或同时替换并删除同一对象/分组")
        if not any(
            [
                self.replace_objects,
                self.remove_ids,
                self.replace_groups,
                self.remove_group_ids,
                self.root_group_id,
                self.pacing_note is not None,
                self.visual_goal is not None,
            ]
        ):
            raise ValueError("必须提交实际修改")
        return self


class SplitCurrentScene(StructuredToolParams):
    scenes: list[SceneBrief] = Field(min_length=2, max_length=4, description="当前幕内的连续子幕，末项覆盖当前幕末段。")
