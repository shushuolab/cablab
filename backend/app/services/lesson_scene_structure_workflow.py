"""v3 制作、独立复核与有界修复。沿用课程检查点及分节并发。"""

import asyncio
import json
import time

from app.schemas.lesson_scene_structure import PatchStructuredScene, SplitCurrentScene, StructuredScene
from app.services.agent_runner import AgentError
from app.services.lesson_scene_render import SceneCompileError
from app.services.lesson_scene_review import review_key, review_scene
from app.services.lesson_scene_routing import ROUTING_VERSION
from app.services.lesson_scene_structure_layout import STRUCTURE_LAYOUT_VERSION, structure_candidates

MAX_CONTENT_ATTEMPTS = 3  # 首稿和两轮内容修复


class StructuredWorkflow:
    @property
    def structured(self) -> bool:
        return self.draft.get("director_protocol", 2) == 3

    @property
    def design_schema(self):
        from app.schemas.lesson_scene_design import DesignScene

        return StructuredScene if self.structured else DesignScene

    def review_allows_publication(self, scene: dict) -> bool:
        result = self.draft.get("reviews", {}).get(review_key(scene, self.script["revision"]), {})
        return result.get("revision") == scene["revision"] and (
            result.get("passed") is True or result.get("layout_fallback") is True
        )

    async def patch_structure(self, params: PatchStructuredScene) -> str:
        entry = self.draft["designs"][self._active_scene_id]
        design = StructuredScene.model_validate(entry["design"])
        data = design.model_dump()
        for field, replacements, removed, attr in [
            ("objects", params.replace_objects, params.remove_ids, "object_id"),
            ("groups", params.replace_groups, params.remove_group_ids, "group_id"),
        ]:
            current = data[field]
            known = {item[attr] for item in current}
            if set(removed) - known:
                raise ValueError(f"不能删除不存在的{field}：{sorted(set(removed) - known)}")
            changed = {getattr(item, attr): item.model_dump() for item in replacements}
            data[field] = [changed.pop(item[attr], item) for item in current if item[attr] not in removed]
            data[field].extend(changed.values())
        connection_order = [obj.object_id for obj in params.replace_objects if obj.kind == "connector"]
        if len(connection_order) > 1:
            by_id = {obj["object_id"]: obj for obj in data["objects"]}
            ordered = iter(by_id[key] for key in connection_order)
            moved = set(connection_order)
            data["objects"] = [next(ordered) if obj["object_id"] in moved else obj for obj in data["objects"]]
        if params.root_group_id is not None:
            data["root_group_id"] = params.root_group_id
        if params.pacing_note is not None:
            data["pacing_note"] = params.pacing_note
        updated = StructuredScene.model_validate(data)
        if updated.model_dump(exclude_defaults=True) == entry["design"] and params.visual_goal in {
            None,
            self.current_brief()["visual_goal"],
        }:
            return json.dumps(
                {
                    "status": "unchanged",
                    "issues": entry.get("issues", []),
                    "next": "当前版本未改变，复用已有预览及独立复核；有阻断问题须实际修改。",
                },
                ensure_ascii=False,
            )
        return await self.save_structure(updated, visual_goal=params.visual_goal)

    async def split_current(self, params: SplitCurrentScene) -> str:
        self.require_workflow_tool("split_scene")
        brief = self.current_brief()
        ids = [beat["beat_id"] for beat in self.current_section["beats"]]
        first, last = ids.index(brief["start_beat_id"]), ids.index(brief["end_beat_id"])
        ends = [ids.index(scene.end_beat_id) if scene.end_beat_id in ids else -1 for scene in params.scenes]
        if ends[-1] != last or any(
            end <= previous for previous, end in zip([first - 1, *ends[:-1]], ends, strict=True)
        ):
            raise ValueError("子幕末段必须在当前幕范围内严格递增，并完整覆盖当前幕")
        if not await self.split_overloaded_scene(reason="导演按教学结构拆幕", briefs=params.scenes):
            raise ValueError("当前幕不能再拆分，或整课幕数已达上限")
        return json.dumps({"status": "split", "next": "程序将制作子幕；复用已保存素材。"}, ensure_ascii=False)

    async def structure_exhausted(self, reason: str) -> str:
        if await self.split_overloaded_scene(reason=reason, repair=True):
            return json.dumps({"status": "split", "reason": reason}, ensure_ascii=False)
        raise AgentError(f"{self._active_scene_id}：{reason}；无法按段落继续拆幕，草稿已保留")

    async def ensure_structure_review(self, scene: dict) -> dict:
        sid = scene["scene_id"]
        entry = self.draft["designs"][sid]
        exhausted = entry.get("content_attempts", 1) >= MAX_CONTENT_ATTEMPTS
        if scene["diagnostics"]:
            entry["issues"] = scene["diagnostics"]
            if exhausted:
                await self.structure_exhausted("两轮内容修复后仍有画面硬诊断")
            return {"passed": False, "needs_split": False, "issues": scene["diagnostics"]}
        result = await review_scene(
            self, scene, StructuredScene.model_validate(entry["design"]), allow_layout_fallback=exhausted
        )
        entry["issues"] = result["issues"]
        entry["review"] = result
        if result["needs_split"] and await self.split_overloaded_scene(
            reason="独立复核要求拆开多个解释任务", repair=True
        ):
            return result
        if result.get("layout_fallback") is True:
            # 独立复核已看过当前版本的真实预览。保留原复核意见及版本，直接保存可播放的画面。
            self.draft["accepted"][sid] = scene["revision"]
            await self.checkpoint("当前幕按排版兜底版本保存")
            return result
        if not result["passed"] and exhausted:
            await self.structure_exhausted("两轮内容修复后仍未通过独立复核")
        await self.checkpoint("画面复核通过" if result["passed"] else "正在修正画面表达")
        return result

    async def save_structure(self, design: StructuredScene, *, visual_goal: str | None = None) -> str:
        brief = self.current_brief()
        cues = {cue["cue_id"] for cue in self.current_cues()}
        if wrong := [obj.object_id for obj in design.objects if obj.cue_id not in cues]:
            raise ValueError(f"这些对象的cue_id不属于当前幕：{wrong}")
        sid = brief["scene_id"]
        previous = self.draft["designs"].get(sid, {})
        serialized = design.model_dump(exclude_defaults=True)
        goal_changed = visual_goal is not None and visual_goal != brief["visual_goal"]
        changed = previous.get("design") != serialized or goal_changed
        attempts = previous.get("content_attempts", 0) + int(changed)
        if attempts > MAX_CONTENT_ATTEMPTS:
            return await self.structure_exhausted("当前幕已达到两轮内容修复上限")
        if goal_changed:
            brief["visual_goal"] = visual_goal
        entry = {
            "design": serialized,
            "visual_goal": brief["visual_goal"],
            "status": "editing",
            "layout_version": STRUCTURE_LAYOUT_VERSION,
            "content_attempts": attempts,
            "repair_run": self.visual_attempt,
            "repair_history": previous.get("repair_history", []),
            "routing_version": ROUTING_VERSION,
        }
        self.draft["designs"][sid] = entry
        self.draft["accepted"].pop(sid, None)
        await self.checkpoint("正在排版教学结构")
        try:
            used = {obj.asset_id for obj in design.objects if obj.kind == "illustration"}
            if missing := used - set(self.draft["assets"]):
                raise SceneCompileError("UNKNOWN_ASSET", "", "asset_id", f"素材不存在：{sorted(missing)}", [])
            materials = {key: await self._material(self.draft["assets"][key]) for key in used}
            began = time.perf_counter()
            candidates = await asyncio.to_thread(structure_candidates, design, brief, materials)
            raster_rejections = []
            for resolved in candidates:
                try:
                    observation = await self.compose(resolved)
                    scene = self.draft["scenes"][sid]
                    if not scene["diagnostics"]:
                        break
                    problems = scene["diagnostics"]
                except (SceneCompileError, ValueError) as error:
                    problems = [getattr(error, "detail", {"code": "SCENE_CONSTRAINT", "message": str(error)})]
                raster_rejections.append(
                    {"candidate": resolved.layout_metadata["selected_candidate"], "issues": problems}
                )
            else:
                raise SceneCompileError(
                    "STRUCTURE_CAPACITY",
                    design.root_group_id,
                    "groups",
                    "所有候选均未通过实际墨迹或动画硬校验",
                    ["精简当前分组或按原文段落拆幕"],
                    raster_rejections,
                )
            self.draft["metrics"].append(
                {
                    "stage": "structure_layout",
                    "scene_id": sid,
                    "seconds": round(time.perf_counter() - began, 3),
                    **resolved.layout_metadata,
                    "raster_rejections": raster_rejections,
                }
            )
            entry.update(status="compiled", compiled_revision=scene["revision"])
            await self.checkpoint("正在独立复核画面")
        except (SceneCompileError, ValueError) as error:
            issue = getattr(error, "detail", {"code": "SCENE_CONSTRAINT", "message": str(error)})
            entry.update(status="repair", issues=[issue])
            self.draft["metrics"].append(
                {"stage": "scene_repair", "scene_id": sid, "issue": issue, "content_attempts": attempts}
            )
            await self.checkpoint("正在修正教学结构")
            if issue.get("code") == "STRUCTURE_CAPACITY" and await self.split_overloaded_scene(
                reason="教学结构容量不足", repair=True
            ):
                return json.dumps({"status": "split", "issues": [issue]}, ensure_ascii=False)
            if attempts >= MAX_CONTENT_ATTEMPTS:
                return await self.structure_exhausted("两轮内容修复后仍无法编译")
            return json.dumps({"status": "needs_repair", "issues": [issue]}, ensure_ascii=False)
        result = await self.ensure_structure_review(scene)
        if self._task_split:
            return json.dumps({"status": "split", "issues": result["issues"]}, ensure_ascii=False)
        if result.get("layout_fallback") is True:
            return json.dumps({"status": "accepted", "issues": result["issues"]}, ensure_ascii=False)
        return self.workflow_observation(
            type(observation)(
                str(observation) + "\n独立复核：" + json.dumps(result, ensure_ascii=False), observation.images
            ),
            scene,
        )
