import assert from "node:assert/strict";
import test from "node:test";
import type { LessonVisualScene } from "../src/services/lessonVisual.ts";
import {
  eraserFrameAt,
  visualFrameAt,
  visualSceneWindows,
} from "../src/utils/lessonVisualTimeline.ts";

function scene(id: string, start: number, end: number, first: number): LessonVisualScene {
  return {
    scene_id: id,
    start,
    end,
    width: 768,
    height: 432,
    visual_goal: id,
    image_url: id,
    parts: [
      {
        name: id,
        start: first,
        end: first + 1,
        action: "fade",
        bounds: [0, 0, 100, 100],
        focus_bounds: [0, 0, 100, 100],
        mask: id,
        mask_url: id,
        motion: [],
        direction: "left_to_right",
        has_hand: false,
        fallback_pixels: 0,
        fallback_ratio: 0,
      },
    ],
  };
}

test("a long opening and a late first object keep the cover visible until actual content", () => {
  const windows = visualSceneWindows([scene("first", 3, 60, 33)]);
  for (const seconds of [0, 3, 15, 32.999])
    assert.equal(visualFrameAt(windows, seconds).kind, "opening");
  assert.deepEqual(visualFrameAt(windows, 33), { kind: "scene", index: 0 });
});

test("hold the previous scene through the next scene's 25-second blank window", () => {
  const windows = visualSceneWindows([scene("first", 3, 60, 3), scene("next", 60, 120, 85)]);
  for (const seconds of [59.9, 60, 70, 83.79])
    assert.deepEqual(visualFrameAt(windows, seconds), { kind: "scene", index: 0 });
  const frame = visualFrameAt(windows, 84.4);
  assert.equal(frame.kind, "transition");
  if (frame.kind === "transition") {
    assert.equal(frame.index, 0);
    assert.equal(frame.next, 1);
    assert.ok(frame.progress > 0 && frame.progress < 1);
  }
  assert.equal(visualFrameAt(windows, 85.05).kind, "transition");
  assert.deepEqual(visualFrameAt(windows, 85.12), { kind: "scene", index: 1 });
});

test("chapter music gaps hold the previous image too, and the last image stays through the outro", () => {
  const windows = visualSceneWindows([scene("next", 65, 120, 65), scene("first", 3, 60, 3)]);
  assert.equal(windows[0]!.scene.scene_id, "first");
  assert.deepEqual(visualFrameAt(windows, 62), { kind: "scene", index: 0 });
  assert.deepEqual(visualFrameAt(windows, 200), { kind: "scene", index: 1 });
});

test("short gaps and simultaneous cuts do not force erasing or reveal future content", () => {
  for (const gap of [0, 0.3, 0.79]) {
    const windows = visualSceneWindows([
      scene("first", 3, 60, 3),
      scene("next", 60, 120, 60 + gap),
    ]);
    assert.deepEqual(visualFrameAt(windows, 60 + gap - 0.001), { kind: "scene", index: 0 });
    assert.deepEqual(visualFrameAt(windows, 60 + gap), { kind: "scene", index: 1 });
  }
});

test("pause, forward/backward seeks and playback rate changes use only the supplied audio time", () => {
  const windows = visualSceneWindows([scene("first", 3, 60, 3), scene("next", 60, 120, 85)]);
  const expected = visualFrameAt(windows, 84.5);
  for (const seconds of [0, 120, 60, 84.5, 84.5, 90, 0]) visualFrameAt(windows, seconds);
  assert.deepEqual(visualFrameAt(windows, 84.5), expected);
  assert.deepEqual(visualFrameAt(windows, 0), { kind: "opening", index: 0 });
  assert.deepEqual(visualFrameAt(windows, 84.5, true), { kind: "scene", index: 0 });
  assert.deepEqual(visualFrameAt(windows, 85, true), { kind: "scene", index: 1 });
});

test("two broad swipes finish before the eraser disappears, then the remaining image fades", () => {
  assert.equal(eraserFrameAt(0.2).strokes[1], 0);
  assert.deepEqual(eraserFrameAt(0.4).strokes, [1, 0]);
  assert.deepEqual(eraserFrameAt(0.76).strokes, [1, 1]);
  assert.equal(eraserFrameAt(0.77).eraserOpacity, 0);
  assert.equal(eraserFrameAt(0.77).imageOpacity, 1);
  assert.ok(eraserFrameAt(0.9).imageOpacity < 1);
  assert.equal(eraserFrameAt(1).imageOpacity, 0);
  assert.deepEqual(eraserFrameAt(0.2), eraserFrameAt(0.2));
});
