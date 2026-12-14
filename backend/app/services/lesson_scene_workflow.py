"""分镜规划与逐幕状态机。AI提交语义，程序绑定ID、版本、布局和下一步。"""

import asyncio
import json
import math
import time

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.prompts.lesson_visual_prompts import LESSON_VISUAL_PROMPT, LESSON_VISUAL_STRUCTURE_PROMPT
from app.schemas.lesson_scene import GenerateAssets
from app.schemas.lesson_scene_design import DesignScene, NoSceneParams, PatchCurrentScene, PlanScenes
from app.schemas.lesson_scene_structure import PatchStructuredScene, SplitCurrentScene, StructuredScene
from app.services.agent_runner import AgentBudgetExceededError, AgentError, AgentResult, AgentRunner, ToolObservation
from app.services.lesson_scene_layout import LAYOUT_VERSION, resolve_layout
from app.services.lesson_scene_render import SceneCompileError, lesson_cues, preview_objects
from app.services.lesson_scene_routing import ROUTING_VERSION
from app.services.lesson_scene_structure_layout import STRUCTURE_LAYOUT_VERSION
from app.services.lesson_scene_structure_workflow import StructuredWorkflow
from app.services.model_resolver import resolve_ai_call

PHASE_THINKING_BUDGET = {"planning": 1536, "compose": 2560, "repair": 1536, "review": 1024}


class SceneWorkflow(StructuredWorkflow):
    def scene_capacity(self, *, repair: bool = False) -> int:
        return min(32, self.max_scenes + (self.repair_scene_reserve if repair else 0))

    def reserved_scene_slots(self) -> int:
        if not self.structured:
            return 0
        return sum(
            max(1, math.ceil(section["duration"] / 45))
            for section in self.sections
            if section["section_id"] != self.current_section["section_id"]
            and section["section_id"] not in self.draft["storyboards"]
        )

    def workflow_state(self) -> None:
        for key in ["storyboards", "designs", "accepted"]:
            self.draft.setdefault(key, {})
        if not hasattr(self, "_active_scene_id"):
            self._active_scene_id = None
            self._pending_preview = None
            self._observed_previews = set()
            self._task_split = False
            self._task_asset_ids = set()

    def current_brief(self) -> dict:
        self.workflow_state()
        for brief in self.draft["storyboards"].get(self.current_section["section_id"], []):
            if brief["scene_id"] == self._active_scene_id:
                return brief
        raise ValueError("当前处于分镜规划阶段，请先plan_scenes")

    def workflow_phase(self) -> str:
        self.workflow_state()
        if self.current_section["section_id"] not in self.draft["storyboards"]:
            return "planning"
        if not self._active_scene_id:
            return "idle"
        entry = self.draft["designs"].get(self._active_scene_id)
        if not entry:
            return "compose"
        scene = self.draft["scenes"].get(self._active_scene_id)
        if scene and entry.get("compiled_revision") == scene["revision"] and entry["status"] == "compiled":
            if self.draft["accepted"].get(self._active_scene_id) == scene["revision"] and (
                not self.structured or self.review_allows_publication(scene)
            ):
                return "accepted"
            return "review"
        return "repair"

    def workflow_available(self, name: str) -> bool:
        phase = self.workflow_phase()
        if (
            self.structured
            and phase == "review"
            and self.review_allows_publication(self.draft["scenes"][self._active_scene_id])
        ):
            return name in {"read_lesson", "inspect_scene", "accept_scene"}
        if self.structured and name == "split_scene":
            if phase not in {"compose", "repair", "review"}:
                return False
            brief = self.current_brief()
            planned = sum(len(items) for items in self.draft["storyboards"].values())
            return (
                brief["start_beat_id"] != brief["end_beat_id"]
                and planned + self.reserved_scene_slots() < self.max_scenes
            )
        return name in {
            "planning": {"read_lesson", "plan_scenes"},
            "compose": {"read_lesson", "generate_assets", "compose_scene"},
            "repair": {"read_lesson", "generate_assets", "patch_scene", "inspect_scene"},
            "review": {"read_lesson", "generate_assets", "patch_scene", "inspect_scene", "accept_scene"},
        }.get(phase, set())

    def require_workflow_tool(self, name: str) -> None:
        if not self.workflow_available(name):
            raise ValueError(f"当前阶段{self.workflow_phase()}不能调用{name}；请使用本轮提供的工具")

    def current_cues(self) -> list[dict]:
        brief = self.current_brief()
        ids = [beat["beat_id"] for beat in self.current_section["beats"]]
        allowed = set(ids[ids.index(brief["start_beat_id"]) : ids.index(brief["end_beat_id"]) + 1])
        return [cue for cue in lesson_cues(self.current_section) if cue["beat_id"] in allowed]

    def workflow_context(self) -> str:
        self.workflow_state()
        section = self.current_section
        data = {
            "current_section": section["section_id"],
            "phase": self.workflow_phase(),
            "assets": self.summary()["assets"],
        }
        if self.structured:
            planned = sum(len(items) for items in self.draft["storyboards"].values())
            data["scene_budget"] = {
                "limit": self.max_scenes,
                "planned": planned,
                "remaining": self.max_scenes - planned,
                "reserved_for_unplanned_sections": self.reserved_scene_slots(),
                "available_for_current": max(0, self.max_scenes - planned - self.reserved_scene_slots()),
            }
        preferences = self.draft.get("preferences", {})
        if preferences.get("requirements") or preferences.get("learning_preferences"):
            data["learner_preferences"] = {
                key: preferences.get(key, "") for key in ("requirements", "learning_preferences")
            }
        if data["phase"] == "planning":
            data.update(
                full_script=[{"section_id": s["section_id"], "text": s["text"]} for s in self.script["sections"]],
                recommended_scenes=min(
                    max(1, math.ceil(section["duration"] / 45)), data["scene_budget"]["available_for_current"]
                )
                if self.structured
                else section["recommended_scenes"],
                beats=[{k: b[k] for k in ["beat_id", "text", "start", "end"]} for b in section["beats"]],
            )
        else:
            data.update(
                scope="只制作current_scene覆盖的段落，事实源仅为下列cues原文。其他幕的目标只供衔接，不要把其他幕内容塞入当前幕。",
                storyboard=self.draft["storyboards"][section["section_id"]],
                current_scene=self.current_brief(),
                cues=[{k: c[k] for k in ["cue_id", "text", "start", "end"]} for c in self.current_cues()],
                split_boundaries=list(dict.fromkeys(c["beat_id"] for c in self.current_cues()))[:-1]
                if self.structured
                else [],
            )
            if entry := self.draft["designs"].get(self._active_scene_id):
                data["current_design"] = entry
        return json.dumps(data, ensure_ascii=False)

    async def read_current(self, _params: NoSceneParams) -> str:
        self.require_workflow_tool("read_lesson")
        return self.workflow_context()

    async def plan_current_section(self, params: PlanScenes) -> str:
        self.require_workflow_tool("plan_scenes")
        ids = [beat["beat_id"] for beat in self.current_section["beats"]]
        ends = [ids.index(brief.end_beat_id) if brief.end_beat_id in ids else -1 for brief in params.scenes]
        if ends[-1] != len(ids) - 1 or any(
            end < 0 or end <= previous for previous, end in zip([-1, *ends[:-1]], ends, strict=True)
        ):
            raise ValueError(f"末段必须严格递增并覆盖最后一段{ids[-1]}；合法段落={ids}")
        planned = sum(len(plan) for plan in self.draft["storyboards"].values())
        reserved = self.reserved_scene_slots()
        if planned + len(params.scenes) + reserved > self.max_scenes:
            raise ValueError(
                f"全课最多{self.max_scenes}幕，未规划小节预留{reserved}幕，当前还可规划{max(0, self.max_scenes - planned - reserved)}幕"
            )
        start, storyboard = 0, []
        for index, (brief, end) in enumerate(zip(params.scenes, ends, strict=True), 1):
            storyboard.append(
                {
                    "scene_id": f"{self.current_section['section_id']}_scene{index}",
                    "section_id": self.current_section["section_id"],
                    "start_beat_id": ids[start],
                    **brief.model_dump(),
                }
            )
            start = end + 1
        self.draft.setdefault("director_protocol", 2)
        self.draft["storyboards"][self.current_section["section_id"]] = storyboard
        await self.checkpoint("分镜规划已保存")
        return json.dumps(
            {"saved": storyboard, "next": "程序将依次分配每幕，无需重复提交幕ID和段落范围。"}, ensure_ascii=False
        )

    async def generate_current_assets(self, params: GenerateAssets) -> str:
        self.require_workflow_tool("generate_assets")
        self._task_asset_ids.update(request.asset_id for request in params.assets)
        return await self.generate(params)

    async def compose_current(self, params: DesignScene) -> str:
        self.require_workflow_tool("compose_scene")
        return await self.save_design(params)

    async def patch_current(self, params: PatchCurrentScene) -> str:
        self.require_workflow_tool("patch_scene")
        if self.structured:
            return await self.patch_structure(params)
        entry = self.draft["designs"][self._active_scene_id]
        design = DesignScene.model_validate(entry["design"])
        known = {obj.object_id for obj in design.objects}
        if missing := set(params.remove_ids) - known:
            raise ValueError(f"不能删除不存在的对象{sorted(missing)}")
        replacements = {obj.object_id: obj for obj in params.replace_objects}
        items = [
            replacements.pop(obj.object_id, obj) for obj in design.objects if obj.object_id not in params.remove_ids
        ]
        items.extend(replacements.values())
        data = {
            "objects": [obj.model_dump() for obj in items],
            "pacing_note": design.pacing_note if params.pacing_note is None else params.pacing_note,
        }
        updated = DesignScene.model_validate(data)
        if updated.model_dump(exclude_defaults=True) == entry["design"]:
            return json.dumps(
                {
                    "status": "unchanged",
                    "issues": entry.get("issues", []),
                    "next": "设计没有实际变化，已有预览继续有效；满意则accept_scene，有具体问题才修改。"
                    if entry["status"] == "compiled"
                    else "草稿没有实际变化，请根据issues提交具体修改。",
                },
                ensure_ascii=False,
            )
        return await self.save_design(updated)

    async def save_design(self, design: DesignScene) -> str:
        if self.structured:
            return await self.save_structure(StructuredScene.model_validate(design))
        brief = self.current_brief()
        cues = {cue["cue_id"] for cue in self.current_cues()}
        if wrong := [obj.object_id for obj in design.objects if obj.cue_id not in cues]:
            raise ValueError(f"这些对象的cue_id不属于当前幕：{wrong}；合法cue_id={sorted(cues)}")
        sid = brief["scene_id"]
        entry = {
            "design": design.model_dump(exclude_defaults=True),
            "status": "editing",
            "layout_version": LAYOUT_VERSION,
        }
        self.draft["designs"][sid] = entry
        self.draft["accepted"].pop(sid, None)
        await self.checkpoint("正在自动排版手绘课堂")
        try:
            used = {obj.asset_id for obj in design.objects if obj.kind == "illustration"}
            if missing := used - set(self.draft["assets"]):
                raise SceneCompileError(
                    "UNKNOWN_ASSET",
                    "",
                    "asset_id",
                    f"素材尚未成功生成{sorted(missing)}",
                    ["调用generate_assets或改用已保存素材ID"],
                )
            materials = {key: await self._material(self.draft["assets"][key]) for key in used}
            began = time.perf_counter()
            resolved = await asyncio.to_thread(resolve_layout, design, brief, materials)
            self.draft["metrics"].append(
                {"stage": "layout", "scene_id": sid, "seconds": round(time.perf_counter() - began, 3)}
            )
            observation = await self.compose(resolved)
            scene = self.draft["scenes"][sid]
            entry.update(status="compiled", compiled_revision=scene["revision"])
            await self.checkpoint("正在复核当前幕预览")
            return self.workflow_observation(observation, scene)
        except (SceneCompileError, ValueError) as error:
            entry.update(
                status="repair", issues=getattr(error, "detail", {"code": "SCENE_CONSTRAINT", "message": str(error)})
            )
            self.draft["metrics"].append({"stage": "scene_repair", "scene_id": sid, "issue": entry["issues"]})
            await self.checkpoint("正在修正当前幕设计")
            # 保留失败草稿与上一版合格画面，AI可直接patch，不必重写整幕。
            return json.dumps(
                {
                    "status": "needs_repair",
                    "issues": entry["issues"],
                    "next": "草稿已保存。用patch_scene只修改问题对象；不要提交像素或重生正确素材。",
                },
                ensure_ascii=False,
            )

    def workflow_observation(self, observation: ToolObservation, scene: dict) -> ToolObservation:
        self._pending_preview = (scene["scene_id"], scene["revision"], tuple(observation.images))
        self._observed_previews.discard((scene["scene_id"], scene["revision"]))
        return ToolObservation(
            str(observation)
            + (
                "\n教学分组已完整排版；必须独立复核通过后才能accept_scene；有问题则patch_scene或split_scene。"
                if self.structured
                else "\n已自动测字与布局；拥挤时会按锚点顺序分栏。实际预览符合原文且没有遮挡后调用accept_scene；需改动则patch_scene。"
            ),
            observation.images,
        )

    async def inspect_current(self, _params: NoSceneParams) -> str:
        self.require_workflow_tool("inspect_scene")
        entry = self.draft["designs"][self._active_scene_id]
        if entry["status"] != "compiled":
            return json.dumps(entry, ensure_ascii=False)
        scene = self.draft["scenes"][self._active_scene_id]
        preview = await asyncio.to_thread(preview_objects, self.folder(scene), scene)
        observation = self.observation(scene, preview)
        observation = ToolObservation(
            str(observation) + "\n当前语义设计：" + json.dumps(entry["design"], ensure_ascii=False), observation.images
        )
        return self.workflow_observation(observation, scene)

    async def accept_current(self, _params: NoSceneParams) -> str:
        self.require_workflow_tool("accept_scene")
        scene = self.draft["scenes"][self._active_scene_id]
        if (scene["scene_id"], scene["revision"]) not in self._observed_previews:
            raise ValueError("当前版本的实际预览尚未发送给模型，不能同一轮提交并确认；先inspect_scene")
        if scene["diagnostics"]:
            raise ValueError("当前幕仍有必须修复的诊断：" + json.dumps(scene["diagnostics"], ensure_ascii=False))
        if self.structured and not self.review_allows_publication(scene):
            raise ValueError("当前版本尚未通过独立视觉复核，不能确认；请修复具体问题")
        self.draft["accepted"][scene["scene_id"]] = scene["revision"]
        await self.checkpoint("当前幕已复核保存")
        return "当前版本已保存，程序将推进到下一幕。"

    def workflow_history(self, messages: list[dict]) -> list[dict]:
        compact = self.compact_history(messages)
        if self._pending_preview:
            sid, revision, urls = self._pending_preview
            actual = {
                part["image_url"]["url"]
                for m in compact
                if isinstance(m.get("content"), list)
                for part in m["content"]
                if part.get("type") == "image_url"
            }
            if set(urls) <= actual:
                self._observed_previews.add((sid, revision))
                self._pending_preview = None
        return compact

    async def workflow_runner(self) -> AgentRunner:
        async with async_session_factory() as db:
            resolved = await resolve_ai_call(db, self.user_id, "easy_lesson_visual", temperature=0.5)
        extra = dict(resolved.extra_body)
        budget_factory = None
        if resolved.enable_thinking and resolved.model.lower().startswith("qwen") and "thinking_budget" not in extra:

            def phase_budget() -> dict:
                return {
                    "thinking_budget": min(
                        get_settings().lesson_visual_thinking_budget,
                        PHASE_THINKING_BUDGET.get(self.workflow_phase(), 1024),
                    )
                }

            budget_factory = phase_budget
        names = {
            "read_lesson",
            "plan_scenes",
            "generate_assets",
            "compose_scene",
            "patch_scene",
            "inspect_scene",
            "accept_scene",
        }
        if self.structured:
            names.add("split_scene")
        runner = AgentRunner(
            client=resolved.client,
            model=resolved.model,
            stream=True,
            enable_thinking=resolved.enable_thinking,
            extra_body=extra,
            extra_body_factory=budget_factory,
            request_timeout=240,
            max_turn_retries=1,
            max_tool_corrections=6,
            max_image_observations=2,
            abort_on_tool_error=names,
            tool_available=self.workflow_available,
            history_transform=self.workflow_history,
            tool_error_groups={name: "scene" for name in names - {"plan_scenes"}},
            tool_error_feedback=lambda name, error: (
                f"{name}未成功：{error}。按当前提供的工具修正，保留已成功素材和对象。"
            ),
        )
        if getattr(self, "evidence_snapshot", None):
            from uuid import UUID

            from app.services.material_grounding import configure_agent

            async with async_session_factory() as source_db:
                await configure_agent(
                    runner,
                    source_db,
                    self.user_id,
                    [UUID(str(k)) for k in self.evidence_kp_ids],
                    snapshot=self.evidence_snapshot,
                    output=lambda: {"storyboards": self.draft.get("storyboards"), "designs": self.draft.get("designs")},
                )
        for name, description, schema, handler in [
            (
                "read_lesson",
                "按需读取程序绑定的当前任务、合法锚点和草稿。初始上下文已有，通常无需调用。",
                NoSceneParams,
                self.read_current,
            ),
            (
                "plan_scenes",
                "规划当前小节的连续分镜；程序自动接续起段并分配幕ID。只需提交末段和教学表达。",
                PlanScenes,
                self.plan_current_section,
            ),
            (
                "generate_assets",
                "批量生成或复用人物/道具，返回实际素材图。描述主体，不生成教学文字。",
                GenerateAssets,
                self.generate_current_assets,
            ),
            (
                "compose_scene",
                "提交当前幕的语义对象。程序自动测字、布局和调度，立即返回实际预览；失败草稿也保留，可局部修改。",
                self.design_schema,
                self.compose_current,
            ),
            (
                "patch_scene",
                "局部修改当前幕的草稿。ID和版本由程序绑定；只替换问题对象，自动重新排版并返回预览。",
                PatchStructuredScene if self.structured else PatchCurrentScene,
                self.patch_current,
            ),
            (
                "inspect_scene",
                "读取当前幕语义草稿和最新实际预览；续跑复核时使用，不返回像素布局参数。",
                NoSceneParams,
                self.inspect_current,
            ),
            (
                "accept_scene",
                "看过当前版本实际预览且满意后确认。程序检查版本与诊断并推进任务；不能与提交/修改放在同一轮调用。",
                NoSceneParams,
                self.accept_current,
            ),
        ]:
            runner.register_tool(name, description, schema, handler)
        if self.structured:
            runner.register_tool(
                "split_scene",
                "按当前幕内部的真实段落拆成连续子幕，复用已有素材。",
                SplitCurrentScene,
                self.split_current,
            )
        return runner

    def scene_needs_work(self, brief: dict) -> bool:
        sid = brief["scene_id"]
        scene = self.draft["scenes"].get(sid)
        if not scene or self.draft["accepted"].get(sid) != scene["revision"]:
            return True
        if self.structured and not self.review_allows_publication(scene):
            return True
        if self.structured and self.draft["designs"][sid].get("layout_version") != STRUCTURE_LAYOUT_VERSION:
            return True
        files = ["image.png", *[part[key] for part in scene["parts"] for key in ["mask", "image"]]]
        return scene.get("compiler_version") != self.compiler_version or not all(
            (self.folder(scene) / file).is_file() for file in files
        )

    def workflow_task_done(self) -> bool:
        if getattr(self, "_task_split", False):
            return True
        if self._active_scene_id is None:
            return self.current_section["section_id"] in self.draft["storyboards"]
        return self.workflow_phase() == "accepted"

    async def split_overloaded_scene(
        self, reason: str = "多段落任务连续超预算", briefs: list | None = None, *, repair: bool = False
    ) -> bool:
        """把持续超预算的未确认幕拆成真实段落任务；不改讲稿，不重生已有素材。"""
        if not self._active_scene_id or self.workflow_phase() == "accepted":
            return False
        storyboard = self.draft["storyboards"][self.current_section["section_id"]]
        extra = len(briefs) - 1 if briefs else 1
        if sum(
            len(items) for items in self.draft["storyboards"].values()
        ) + extra + self.reserved_scene_slots() > self.scene_capacity(repair=repair):
            return False
        brief = self.current_brief()
        beats = self.current_section["beats"]
        ids = [beat["beat_id"] for beat in beats]
        first, last = ids.index(brief["start_beat_id"]), ids.index(brief["end_beat_id"])
        if first == last:
            return False
        middle = (beats[first]["start"] + beats[last]["end"]) / 2
        if self.structured:
            entry = self.draft["designs"].get(self._active_scene_id, {})
            cue_map = {cue["cue_id"]: cue for cue in self.current_cues()}
            design = entry.get("design", {})
            object_cues = {obj["object_id"]: obj["cue_id"] for obj in design.get("objects", [])}
            groups = {group["group_id"]: group for group in design.get("groups", [])}

            def group_cue(key: str) -> str | None:
                if key in object_cues:
                    return object_cues[key]
                group = groups.get(key, {})
                children = [*group.get("children", []), *([group["title_id"]] if group.get("title_id") else [])]
                anchors = [cue for child in children if (cue := group_cue(child)) in cue_map]
                return min(anchors, key=lambda cue: cue_map[cue]["start"]) if anchors else None

            for group_id in groups:
                # 根组涵盖整幕，没有更明确的局部边界时仍采用实际时长中点。
                if group_id != design.get("root_group_id") and (anchor := group_cue(group_id)):
                    object_cues[group_id] = anchor
            for issue in entry.get("issues", []):
                cue_id = issue.get("cue_id") or object_cues.get(issue.get("object_id"))
                if cue_id in cue_map:
                    middle = cue_map[cue_id]["start"]
                    break
        boundary = min(range(first, last), key=lambda index: abs(beats[index]["end"] - middle))
        sid = self._active_scene_id
        replacement = [
            {
                **brief,
                "scene_id": sid + "_a",
                "end_beat_id": ids[boundary],
                "visual_goal": "仅根据当前幕原文设计教学表达。起始内容："
                + (beats[first].get("sentences") or [{"text": beats[first]["text"]}])[0]["text"][:180],
            },
            {
                **brief,
                "scene_id": sid + "_b",
                "start_beat_id": ids[boundary + 1],
                "visual_goal": "仅根据当前幕原文设计教学表达。起始内容："
                + (beats[boundary + 1].get("sentences") or [{"text": beats[boundary + 1]["text"]}])[0]["text"][:180],
            },
        ]
        if briefs:
            replacement, start = [], first
            for index, child in enumerate(briefs):
                replacement.append(
                    {
                        **brief,
                        **child.model_dump(),
                        "start_beat_id": ids[start],
                        "scene_id": sid + "_" + chr(97 + index),
                    }
                )
                start = ids.index(child.end_beat_id) + 1
        if any(len(item["scene_id"]) > 64 for item in replacement):
            return False
        self.draft.setdefault("superseded_scenes", {})[sid] = {
            "design": self.draft["designs"].pop(sid, None),
            "compiled_scene": self.draft["scenes"].pop(sid, None),
            "reason": reason,
        }
        position = next(index for index, item in enumerate(storyboard) if item["scene_id"] == sid)
        storyboard[position : position + 1] = replacement
        self.draft["accepted"].pop(sid, None)
        self._pending_preview = None
        self._task_split = True
        self.draft["metrics"].append(
            {
                "stage": "scene_split",
                "scene_id": sid,
                "reason": reason,
                "replacement_ids": [item["scene_id"] for item in replacement],
            }
        )
        await self.checkpoint("正在分段制作复杂画面")
        return True

    def workflow_task_snapshot(self) -> str:
        """只有本任务的产出才能换取预算续跑，其他并发小节的进展不计入。"""
        return json.dumps(
            {
                "storyboard": self.draft["storyboards"].get(self.current_section["section_id"]),
                "design": self.draft["designs"].get(self._active_scene_id),
                "assets": {key: self.draft["assets"].get(key) for key in self._task_asset_ids},
            },
            sort_keys=True,
            ensure_ascii=False,
        )

    async def run_workflow_task(self, runner: AgentRunner) -> AgentResult:
        began = time.perf_counter()
        self._task_asset_ids = set()
        for attempt in range(2):
            previous = self.workflow_task_snapshot()
            try:
                messages = [
                    {
                        "role": "system",
                        "content": LESSON_VISUAL_STRUCTURE_PROMPT if self.structured else LESSON_VISUAL_PROMPT,
                    },
                    {
                        "role": "user",
                        "content": "完成程序分配的当前任务。以下是定稿与任务状态数据：\n" + self.workflow_context(),
                    },
                ]
                if self.workflow_phase() == "review":
                    # 恢复任务时主动附上真实预览，避免让AI多调一次inspect。
                    scene = self.draft["scenes"][self._active_scene_id]
                    preview = await asyncio.to_thread(preview_objects, self.folder(scene), scene)
                    observation = self.workflow_observation(self.observation(scene, preview), scene)
                    messages.append(
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": "程序恢复的当前版本实际预览，请观察后确认或局部修改。"},
                                *[{"type": "image_url", "image_url": {"url": url}} for url in observation.images],
                            ],
                        }
                    )
                result = await runner.run(
                    messages=messages,
                    max_iterations=16,
                    max_tokens=6500,
                    max_total_tokens=100000,
                    completion_check=lambda _text: self.workflow_completion(),
                    max_completion_rounds=2,
                    stop_when=self.workflow_task_done,
                )
                if not self.workflow_task_done():
                    raise AgentError("当前任务未通过程序确认")
                self.draft["metrics"].append(
                    {
                        "stage": "director_task",
                        "section_id": self.current_section["section_id"],
                        "scene_id": self._active_scene_id,
                        "iterations": result.iterations,
                        "total_tokens": result.total_tokens,
                        "seconds": round(time.perf_counter() - began, 3),
                    }
                )
                return result
            except AgentBudgetExceededError:
                current = self.workflow_task_snapshot()
                if attempt or previous == current:
                    if attempt and previous != current and await self.split_overloaded_scene():
                        return AgentResult()
                    raise
                self.draft["metrics"].append({"stage": "director_resume", "scene_id": self._active_scene_id})
                await self.checkpoint("正在继续当前幕草稿")
                # 新上下文必须重新接收该版本的实际预览，下一轮会主动附图。
                self._observed_previews.clear()
                self._pending_preview = None

    async def workflow_completion(self) -> list[str]:
        return (
            []
            if self.workflow_task_done()
            else ["当前任务未完成，请使用当前提供的工具保存设计、修正具体诊断，并看实际预览后确认。"]
        )

    async def run_section(self, section: dict) -> None:
        self.workflow_state()
        self.current_section = section
        self._active_scene_id = None
        self._task_split = False
        if section["section_id"] not in self.draft["storyboards"]:
            # 旧版已完整编译的草稿可原样恢复，不强制重新调用AI。
            if self.scenes(section["section_id"]) and not await self.deficiencies():
                return
            await self.run_workflow_task(await self.workflow_runner())
        failed = set()
        while True:
            self._task_split = False
            pending = [
                brief
                for brief in self.draft["storyboards"][section["section_id"]]
                if brief["scene_id"] not in failed and self.scene_needs_work(brief)
            ]
            if not pending:
                break
            brief = pending[0]
            sid = brief["scene_id"]
            try:
                await self.run_scene(brief)
                self.draft.get("scene_failures", {}).pop(sid, None)
            except AgentError as error:
                failed.add(sid)
                self.draft.setdefault("scene_failures", {})[sid] = {
                    "error": str(error)[:2000],
                    "run": self.visual_attempt,
                }
                await self.checkpoint("本幕草稿已保留，正在继续其他画面")
        if failed:
            raise AgentError("以下画面未完成，其他进度已保存：" + "、".join(sorted(failed)))
        if errors := await self.deficiencies():
            raise ValueError("；".join(errors))

    async def run_scene(self, brief: dict) -> None:
        self._active_scene_id = brief["scene_id"]
        resumes = sum(
            metric.get("stage") == "director_resume" and metric.get("scene_id") == self._active_scene_id
            for metric in self.draft["metrics"]
        )
        if resumes >= 2 and await self.split_overloaded_scene():
            return
        entry = self.draft["designs"].get(self._active_scene_id)
        if self.structured and entry and entry.get("repair_run", 1) != self.visual_attempt:
            entry.setdefault("repair_history", []).append(
                {"run": entry.get("repair_run", 1), "content_attempts": entry.get("content_attempts", 0)}
            )
            entry.update(content_attempts=0, repair_run=self.visual_attempt)
        scene = self.draft["scenes"].get(self._active_scene_id)
        if entry and (
            entry["status"] == "editing"
            or (self.structured and entry.get("layout_version") != STRUCTURE_LAYOUT_VERSION)
            or (self.structured and entry.get("routing_version") != ROUTING_VERSION)
            or (
                entry["status"] == "repair"
                and entry.get("layout_version") != (STRUCTURE_LAYOUT_VERSION if self.structured else LAYOUT_VERSION)
            )
        ):
            # 中断的编译或布局器升级，先用已保存语义重编，不重新设计/生图。
            await self.save_design(self.design_schema.model_validate(entry["design"]))
            if self._task_split:
                return
            entry = self.draft["designs"][self._active_scene_id]
            scene = self.draft["scenes"].get(self._active_scene_id)
        if entry and entry["status"] == "compiled" and scene:
            required = ["image.png", *[part[key] for part in scene["parts"] for key in ["mask", "image"]]]
            if scene.get("compiler_version") != self.compiler_version or not all(
                (self.folder(scene) / file).is_file() for file in required
            ):
                await self.save_design(self.design_schema.model_validate(entry["design"]))
                if self._task_split:
                    return
        entry = self.draft["designs"].get(self._active_scene_id)
        scene = self.draft["scenes"].get(self._active_scene_id)
        if self.structured and scene and entry and entry["status"] == "compiled":
            await self.ensure_structure_review(self.draft["scenes"][self._active_scene_id])
            if self._task_split:
                return
        if self.workflow_task_done():
            return
        await self.run_workflow_task(await self.workflow_runner())

    async def run_workflow(self) -> dict:
        self.workflow_state()

        async def make_section(section: dict) -> None:
            worker = self if len(self.sections) == 1 else self.section_worker(section)
            began = time.perf_counter()
            outcome = "completed"
            try:
                await worker.run_section(section)
            except BaseException:
                outcome = "interrupted"
                raise
            finally:
                self.draft["metrics"].append(
                    {
                        "stage": "section_total",
                        "section_id": section["section_id"],
                        "seconds": round(time.perf_counter() - began, 3),
                        "outcome": outcome,
                    }
                )
            await worker.checkpoint("本节图解已完成")

        tasks = [asyncio.create_task(make_section(section)) for section in self.sections]
        try:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            if errors := [result for result in results if isinstance(result, BaseException)]:
                raise errors[0]
        except BaseException:
            # 普通失败等待其他节完成；外部取消仍须等待所有工作退出后才允许失败/重试。
            for task in tasks:
                if not task.done() and not task.cancelling():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.checkpoint("图解进度已保存")
            raise
        self._active_scene_id = None
        for section in self.sections:
            self.current_section = section
            if errors := await self.deficiencies():
                raise ValueError("；".join(errors))
            if section["section_id"] in self.draft["storyboards"]:
                for brief in self.draft["storyboards"][section["section_id"]]:
                    sid = brief["scene_id"]
                    if self.draft["accepted"].get(sid) != self.draft["scenes"][sid]["revision"]:
                        raise ValueError(f"{sid}的最新预览尚未复核确认")
        return await self.publish()
