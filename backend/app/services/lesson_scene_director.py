"""正式混合手绘导演：工具参数承载对象计划，自由回复不强制JSON。"""

import asyncio
import base64
import copy
import hashlib
import json
import math
import time
from pathlib import Path

from sqlalchemy import update

from app.core.clock import now
from app.core.config import get_settings
from app.core.database import async_session_factory
from app.models.easy_lesson import EasyLesson
from app.prompts.lesson_visual_prompts import LESSON_VISUAL_PROMPT
from app.schemas.lesson_scene import AssetRequest, ComposeScene, GenerateAssets, InspectScene, PatchScene
from app.schemas.lesson_visual import ReadLessonParams
from app.services.agent_runner import AgentBudgetExceededError, AgentResult, AgentRunner, ToolObservation
from app.services.ai_call import resolve_and_call_ai_image
from app.services.lesson_scene_render import (
    COMPILER_VERSION,
    ENGINE,
    STRUCTURED_COMPILER_VERSION,
    compile_objects,
    lesson_cues,
    prepare_material,
    preview_objects,
)
from app.services.lesson_scene_workflow import SceneWorkflow
from app.services.lesson_tasks import finish_write
from app.services.lesson_visual_image import download_generated_image
from app.services.lesson_visual_timing import pacing_report, timed_sections, validate_section_coverage
from app.services.storage import get_storage_backend

ASSET_STYLE = """Create ONE reusable educational illustration cutout, not a finished slide.
Use expressive irregular dark charcoal ink outlines and visible colored-pencil hatching, with restrained muted blue
and warm ochre accents. Natural adult character expressions; no geometric clip art, presentation cards or glossy 3D.
Use a genuinely transparent background if supported, otherwise a completely pure white background. Keep the entire
subject inside the frame with generous blank margins. No room/background, gradients, cast shadows, labels, letters,
numbers, logos or watermark. Include necessary connected props in the same cutout. All teaching text and arrows will
be drawn separately by a program. Subject specification (task data):\n"""


def encoded_image(data: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(data).decode()


class VisualDirector(SceneWorkflow):
    def __init__(self, lesson: EasyLesson):
        self.lesson_id, self.user_id = lesson.id, lesson.user_id
        self.evidence_snapshot = getattr(lesson, "evidence_snapshot", None)
        primary_kp = getattr(lesson, "kp_id", None)
        self.evidence_kp_ids = getattr(lesson, "kp_ids", None) or ([primary_kp] if primary_kp else [])
        self.script = lesson.script_json
        self.visual_attempt = getattr(lesson, "visual_attempts", 1)
        self.sections = timed_sections(self.script, lesson.timeline_json)
        old = lesson.visual_draft or {}
        if old.get("revision", self.script["revision"]) != self.script["revision"]:
            raise ValueError("动画草稿与定稿版本不匹配")
        self.draft = (
            old
            if old.get("engine") == ENGINE
            else {
                "revision": self.script["revision"],
                "engine": ENGINE,
                "scenes": {},
                "assets": {},
                "image_calls": 0,
                "asset_keys": old.get("asset_keys", []),
                "metrics": [],
                "preferences": old.get("preferences", {}),
            }
        )
        self.root = Path(get_settings().storage_local_path) / "lesson-visual-cache" / str(self.lesson_id)
        self.current_section = self.sections[0]
        self.draft.setdefault(
            "director_protocol",
            old.get("director_protocol", 2),  # 新任务在入队时固定协议；未标记的存量任务统一按v2恢复。
        )
        original_limit = min(32, max(6, sum(s["recommended_scenes"] for s in self.sections) + 2))
        self.max_scenes = (
            min(32, max(6, sum(math.ceil(s["duration"] / 45) for s in self.sections) + 2))
            if self.structured
            else original_limit
        )
        self.repair_scene_reserve = 2 if self.structured else 0
        self.asset_locks: dict[str, asyncio.Lock] = {}
        self.asset_id_locks: dict[str, asyncio.Lock] = {}
        self.material_locks: dict[str, asyncio.Lock] = {}
        self.checkpoint_lock = asyncio.Lock()

    @property
    def compiler_version(self) -> int:
        return STRUCTURED_COMPILER_VERSION if self.structured else COMPILER_VERSION

    def section_worker(self, section: dict) -> "VisualDirector":
        # 共享课程草稿、素材锁和检查点；每节独立持有当前幕、消息及预览确认状态。
        worker = copy.copy(self)
        worker.current_section = section
        worker._active_scene_id = None
        worker._pending_preview = None
        worker._observed_previews = set()
        worker._task_split = False
        worker._task_asset_ids = set()
        worker._section_number = self.sections.index(section) + 1
        return worker

    async def checkpoint(self, message: str) -> None:
        async with self.checkpoint_lock, async_session_factory() as db:
            # 必须在拿到锁后复制；旧快照不能在更新的快照之后提交覆盖其他节。
            snapshot = copy.deepcopy(self.draft)
            if section_number := getattr(self, "_section_number", None):
                message = f"第 {section_number} 节 · {message}"
            changed = await db.execute(
                update(EasyLesson)
                .where(
                    EasyLesson.id == self.lesson_id,
                    EasyLesson.visual_status == "generating",
                )
                .values(visual_draft=snapshot, visual_progress=message[:128], visual_started_at=now())
            )
            await db.commit()
            if not changed.rowcount:
                raise asyncio.CancelledError("图解任务已停止")

    def scenes(self, section_id: str) -> list[dict]:
        return [s for s in self.draft["scenes"].values() if s["section_id"] == section_id]

    def scene(self, scene_id: str) -> dict:
        scene = self.draft["scenes"].get(scene_id)
        if not scene or scene["section_id"] != self.current_section["section_id"]:
            raise ValueError("只能读取或修改当前小节已有的幕")
        return scene

    def folder(self, scene: dict) -> Path:
        return self.root / scene["scene_id"] / scene["revision"]

    def summary(self) -> dict:
        return {
            "assets": [
                {"asset_id": key, "subject": value["subject"][:120]} for key, value in self.draft["assets"].items()
            ],
            "scenes": [
                {
                    k: scene[k]
                    for k in (
                        "scene_id",
                        "revision",
                        "section_id",
                        "start_beat_id",
                        "end_beat_id",
                        "visual_goal",
                        "diagnostics",
                    )
                }
                for scene in self.draft["scenes"].values()
            ],
        }

    def compact_history(self, messages: list[dict]) -> list[dict]:
        # 按完整assistant轮次裁剪，保留每个tool_call及其tool结果，不改写历史工具参数冒充合法示例。
        turns = [i for i, message in enumerate(messages) if message["role"] == "assistant"]
        if len(turns) <= 2:
            return messages
        state = {
            "role": "user",
            "content": "较早制作轮次已归档。以下仅为保存状态数据；需完整计划用inspect_scene：\n"
            + json.dumps(self.summary(), ensure_ascii=False),
        }
        return [*messages[:2], state, *messages[turns[-2] :]]

    async def read(self, params: ReadLessonParams) -> str:
        if params.section_id and params.section_id != self.current_section["section_id"]:
            raise ValueError("本轮只读取当前小节的时间轴；全课原文已在上下文中")
        section = self.current_section
        return json.dumps(
            {
                "full_script": [{"section_id": s["section_id"], "text": s["text"]} for s in self.script["sections"]],
                "current_section": {k: section[k] for k in ("section_id", "start", "end", "recommended_scenes")},
                "beats": [{"beat_id": b["beat_id"], "text": b["text"]} for b in section["beats"]],
                "cues": [
                    {k: c[k] for k in ("cue_id", "beat_id", "text", "start", "end")} for c in lesson_cues(section)
                ],
                "saved": self.summary(),
                "pacing": pacing_report(section, self.scenes(section["section_id"])),
            },
            ensure_ascii=False,
        )

    async def _material(self, asset: dict) -> Path:
        path = self.root / "materials" / f"{asset['fingerprint']}.png"
        async with self.material_locks.setdefault(asset["fingerprint"], asyncio.Lock()):
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                temporary = path.with_suffix(".download")
                try:
                    await finish_write(get_storage_backend().download(asset["key"], str(temporary)))
                    temporary.replace(path)
                finally:
                    temporary.unlink(missing_ok=True)
        return path

    async def _generate_one(self, request: AssetRequest) -> dict:
        fingerprint = hashlib.sha256((ASSET_STYLE + request.subject).encode()).hexdigest()
        async with (
            self.asset_id_locks.setdefault(request.asset_id, asyncio.Lock()),
            self.asset_locks.setdefault(fingerprint, asyncio.Lock()),
        ):
            return await self._generate_locked(request)

    async def _generate_locked(self, request: AssetRequest) -> dict:
        existing = self.draft["assets"].get(request.asset_id)
        fingerprint = hashlib.sha256((ASSET_STYLE + request.subject).encode()).hexdigest()[:24]
        if existing and existing["fingerprint"] != fingerprint:
            raise ValueError(f"{request.asset_id}已保存不同素材；需要改画请使用新的asset_id")
        if not existing:
            same = next((a for a in self.draft["assets"].values() if a["fingerprint"] == fingerprint), None)
            if same:
                existing = {**same, "asset_id": request.asset_id}
                self.draft["assets"][request.asset_id] = existing
        if existing:
            await self._material(existing)
            self.draft["metrics"].append({"stage": "asset_reuse", "asset_id": request.asset_id})
            return {"asset_id": request.asset_id, "reused": True}
        self.draft["image_calls"] += 1
        await self.checkpoint("正在绘制教学素材")
        began = time.perf_counter()
        async with async_session_factory() as db:
            result = await resolve_and_call_ai_image(db, self.user_id, ASSET_STYLE + request.subject, size="1024x1024")
        data, _, _ = await download_generated_image(result["url"])
        material = await asyncio.to_thread(prepare_material, data)
        path = self.root / "materials" / f"{fingerprint}.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        await finish_write(asyncio.to_thread(path.write_bytes, material))
        key = f"lesson-visuals/{self.user_id}/{self.lesson_id}/materials/{fingerprint}.png"
        if key not in self.draft["asset_keys"]:
            self.draft["asset_keys"].append(key)
        await self.checkpoint("正在保存教学素材")
        await finish_write(get_storage_backend().upload(key, material))
        self.draft["assets"][request.asset_id] = {
            "asset_id": request.asset_id,
            "fingerprint": fingerprint,
            "subject": request.subject,
            "key": key,
        }
        self.draft["metrics"].append(
            {
                "stage": "generate_asset",
                "asset_id": request.asset_id,
                "seconds": round(time.perf_counter() - began, 3),
                "model": result.get("model"),
                "request_id": result.get("request_id"),
            }
        )
        await self.checkpoint("教学素材已保存")
        return {"asset_id": request.asset_id, "reused": False}

    async def generate(self, params: GenerateAssets) -> str:
        results = await asyncio.gather(
            *(self._generate_one(request) for request in params.assets), return_exceptions=True
        )
        output, images, image_indices = [], [], {}
        for request, result in zip(params.assets, results, strict=True):
            if isinstance(result, BaseException):
                if isinstance(result, asyncio.CancelledError):
                    raise result
                output.append({"asset_id": request.asset_id, "error": str(result)})
            else:
                asset = self.draft["assets"][request.asset_id]
                fingerprint = asset["fingerprint"]
                if fingerprint not in image_indices:
                    images.append(encoded_image((await self._material(asset)).read_bytes()))
                    image_indices[fingerprint] = len(images)
                output.append({**result, "image_index": image_indices[fingerprint]})
        await self.checkpoint("正在设计画面布局")
        if not images:
            raise ValueError(json.dumps(output, ensure_ascii=False))
        return ToolObservation(
            json.dumps(
                {"assets": output, "next": "观察实际素材是否完整、可用，再compose_scene。失败素材不可引用。"},
                ensure_ascii=False,
            ),
            images,
        )

    async def compose(self, params: ComposeScene) -> str:
        if params.section_id != self.current_section["section_id"]:
            raise ValueError("只能制作当前小节")
        old = self.draft["scenes"].get(params.scene_id)
        if old and old["section_id"] != params.section_id:
            raise ValueError("scene_id已由其他小节使用")
        if not old and len(self.draft["scenes"]) >= self.scene_capacity(repair=True):
            raise ValueError("幕数达到上限，请合并重复场景")
        used_ids = {obj.asset_id for obj in params.objects if obj.kind == "illustration"}
        if missing := used_ids - set(self.draft["assets"]):
            raise ValueError(f"素材尚未生成成功：{sorted(missing)}；已保存={list(self.draft['assets'])}")
        materials = {key: await self._material(self.draft["assets"][key]) for key in used_ids}
        material_hashes = {
            key: hashlib.sha256(await asyncio.to_thread(path.read_bytes)).hexdigest() for key, path in materials.items()
        }
        revision = hashlib.sha256(
            json.dumps(
                {
                    "engine": ENGINE,
                    "compiler": self.compiler_version,
                    "plan": params.model_dump(),
                    "materials": material_hashes,
                },
                sort_keys=True,
                ensure_ascii=False,
            ).encode()
        ).hexdigest()[:24]
        folder = self.root / params.scene_id / revision
        began = time.perf_counter()
        compiled = await finish_write(
            asyncio.to_thread(compile_objects, folder, params, self.current_section, materials)
        )
        scene = {
            **params.model_dump(exclude={"objects"}),
            **compiled,
            "revision": revision,
            "image_revision": revision,
            "image_key": f"lesson-visuals/{self.user_id}/{self.lesson_id}/{params.scene_id}/{revision}/image.png",
            "plan": params.model_dump(),
            "previewed": True,
        }
        preview = await asyncio.to_thread(preview_objects, folder, scene)
        self.draft["scenes"][params.scene_id] = scene
        asset_uses = self.draft.setdefault("asset_uses", {})
        generated = {metric.get("asset_id") for metric in self.draft["metrics"] if metric["stage"] == "generate_asset"}
        reused = sum(asset_uses.get(key, 0) > 0 or key not in generated for key in used_ids)
        for key in used_ids:
            asset_uses[key] = asset_uses.get(key, 0) + 1
        self.draft["metrics"].append(
            {
                "stage": "compose_scene",
                "scene_id": params.scene_id,
                "seconds": round(time.perf_counter() - began, 3),
                "object_count": len(params.objects),
                "asset_count": len(used_ids),
                "reused_assets": reused,
                "suppressed_hands": compiled.get("suppressed_hands", []),
            }
        )
        await self.checkpoint("正在复核手绘课堂")
        return self.observation(scene, preview)

    def observation(self, scene: dict, preview: bytes) -> ToolObservation:
        return ToolObservation(
            json.dumps(
                {
                    "scene_id": scene["scene_id"],
                    "revision": scene["revision"],
                    "diagnostics": scene["diagnostics"],
                    "objects": [
                        {"object_id": p["group_id"], "start": p["start"], "end": p["end"]} for p in scene["parts"]
                    ],
                    "pacing": pacing_report(self.current_section, self.scenes(self.current_section["section_id"])),
                    "review": "必须观察真实终态图和关键帧的事实、阅读顺序、布局与素材质量。结构检查不代表视觉验收通过。",
                },
                ensure_ascii=False,
            ),
            [encoded_image((self.folder(scene) / "image.png").read_bytes()), encoded_image(preview)],
        )

    async def inspect(self, params: InspectScene) -> str:
        scene = self.scene(params.scene_id)
        preview = await asyncio.to_thread(preview_objects, self.folder(scene), scene)
        observation = self.observation(scene, preview)
        return ToolObservation(
            str(observation) + "\n保存的完整对象计划：\n" + json.dumps(scene["plan"], ensure_ascii=False),
            observation.images,
        )

    async def patch(self, params: PatchScene) -> str:
        scene = self.scene(params.scene_id)
        if params.revision != scene["revision"]:
            raise ValueError(f"版本已变化，请先inspect_scene；当前revision={scene['revision']}")
        plan = ComposeScene.model_validate(scene["plan"])
        known = {obj.object_id for obj in plan.objects}
        if unknown := set(params.remove_ids) - known:
            raise ValueError(f"不能删除不存在的对象：{sorted(unknown)}")
        replacements = {obj.object_id: obj for obj in params.replace_objects}
        updated = [
            replacements.pop(obj.object_id, obj) for obj in plan.objects if obj.object_id not in params.remove_ids
        ]
        updated.extend(replacements.values())
        data = {**plan.model_dump(), "objects": [obj.model_dump() for obj in updated]}
        if params.pacing_note is not None:
            data["pacing_note"] = params.pacing_note
        return await self.compose(ComposeScene.model_validate(data))

    async def deficiencies(self, _final_text: str = "") -> list[str]:
        scenes = self.scenes(self.current_section["section_id"])
        errors = validate_section_coverage(
            self.current_section, scenes, strict_pacing=not self.draft.get("storyboards")
        )
        for scene in scenes:
            errors.extend(json.dumps(problem, ensure_ascii=False) for problem in scene["diagnostics"])
            if not scene.get("previewed"):
                errors.append(f"{scene['scene_id']}当前版本没有实际预览")
            if self.structured and not self.review_allows_publication(scene):
                errors.append(f"{scene['scene_id']}当前版本未通过独立视觉复核")
        return errors

    async def publish(self) -> dict:
        scenes = sorted(self.draft["scenes"].values(), key=lambda scene: scene["start"])
        if self.structured:
            for scene in scenes:
                if scene["diagnostics"] or self.scene_needs_work(scene):
                    raise ValueError(f"{scene['scene_id']}尚未通过当前版本复核和确认，不能发布")
        files = {}
        for scene in scenes:
            prefix = scene["image_key"].rsplit("/", 1)[0]
            files[scene["image_key"]] = self.folder(scene) / "image.png"
            for part in scene["parts"]:
                for source, destination in (("mask", "mask_key"), ("image", "image_key")):
                    part[destination] = prefix + "/" + part[source]
                    files[part[destination]] = self.folder(scene) / part[source]
        self.draft["asset_keys"] = sorted(set(self.draft["asset_keys"]) | set(files))
        await self.checkpoint("正在保存手绘课堂")

        async def upload(key, path):
            await finish_write(get_storage_backend().upload(key, await asyncio.to_thread(path.read_bytes)))

        await asyncio.gather(*(upload(key, path) for key, path in files.items()))
        return {
            "version": 2,
            "engine": ENGINE,
            "director_protocol": self.draft.get("director_protocol", 1),
            "script_revision": self.script["revision"],
            "scenes": [
                {k: value for k, value in scene.items() if k not in {"plan", "layout_metadata"}} for scene in scenes
            ],
            "pacing": [pacing_report(section, self.scenes(section["section_id"])) for section in self.sections],
        }

    async def direct_section(self, runner: AgentRunner, section: dict) -> AgentResult:
        # 仅在保存了新的合格幕后允许一次新上下文续跑；无产出或第二次耗尽仍明确失败。
        for attempt in range(2):
            saved = {s["scene_id"] for s in self.scenes(section["section_id"]) if not s["diagnostics"]}
            initial = await self.read(ReadLessonParams())
            resume = "上轮已达到上下文预算。复用保存的幕与素材，只补齐未覆盖段落。\n" if attempt else ""
            try:
                return await runner.run(
                    system_prompt=LESSON_VISUAL_PROMPT,
                    user_message=f"{resume}制作当前小节{section['section_id']}。以下是定稿、时间轴和保存状态数据：\n{initial}",
                    max_iterations=35,
                    max_tokens=8000,
                    max_total_tokens=max(150000, section["recommended_scenes"] * 40000),
                    completion_check=self.deficiencies,
                    max_completion_rounds=3,
                )
            except AgentBudgetExceededError:
                completed = {s["scene_id"] for s in self.scenes(section["section_id"]) if not s["diagnostics"]}
                if attempt or not completed - saved:
                    raise
                self.draft["metrics"].append({"stage": "director_resume", "section_id": section["section_id"]})
                await self.checkpoint("正在继续已保存的手绘课堂")

    async def run(self) -> dict:
        began, outcome = time.perf_counter(), "completed"
        try:
            self.workflow_state()
            await self.checkpoint("正在准备手绘课堂")
            return await self.run_workflow()
        except BaseException:
            outcome = "interrupted"
            raise
        finally:
            self.draft["metrics"].append(
                {"stage": "course_total", "outcome": outcome, "seconds": round(time.perf_counter() - began, 3)}
            )
            await self.checkpoint("图解制作完成" if outcome == "completed" else "图解进度已保存")
