import type { LessonVisualScene } from "@/services/lessonVisual";

export interface VisualSceneWindow {
  scene: LessonVisualScene;
  revealAt: number;
  finishedAt: number;
}

export type VisualFrame =
  | { kind: "opening"; index: 0 }
  | { kind: "scene"; index: number }
  | { kind: "transition"; index: number; next: number; progress: number };

const clamp = (value: number) => Math.max(0, Math.min(1, value));
const ease = (value: number) => {
  const x = clamp(value);
  return x * x * (3 - 2 * x);
};

export const eraserStrokes = [
  [0.16, 0.31, 0.84, 0.45],
  [0.84, 0.6, 0.16, 0.74],
] as const;

export function eraserFrameAt(progress: number) {
  const first = ease(progress / 0.32);
  const second = ease((progress - 0.42) / 0.32);
  const stroke = progress < 0.32 ? eraserStrokes[0] : eraserStrokes[1];
  const moving = progress < 0.32 ? first : second;
  // Lift the eraser between the two swipes without erasing the travel path.
  const travel = ease((progress - 0.32) / 0.1);
  const x =
    progress >= 0.32 && progress < 0.42
      ? eraserStrokes[0][2] + (eraserStrokes[1][0] - eraserStrokes[0][2]) * travel
      : stroke[0] + (stroke[2] - stroke[0]) * moving;
  const y =
    progress >= 0.32 && progress < 0.42
      ? eraserStrokes[0][3] + (eraserStrokes[1][1] - eraserStrokes[0][3]) * travel
      : stroke[1] + (stroke[3] - stroke[1]) * moving;
  return {
    strokes: [first, second],
    x,
    y,
    eraserOpacity: ease(progress / 0.05) * (1 - ease((progress - 0.7) / 0.06)),
    imageOpacity: 1 - ease((progress - 0.78) / 0.22),
  };
}

export function visualSceneWindows(scenes: LessonVisualScene[]): VisualSceneWindow[] {
  return [...scenes]
    .sort((a, b) => a.start - b.start)
    .filter((scene) => scene.parts.some((part) => part.end > part.start))
    .map((scene) => ({
      scene,
      revealAt: Math.max(scene.start, Math.min(...scene.parts.map((part) => part.start))),
      finishedAt: Math.max(scene.end, ...scene.parts.map((part) => part.end)),
    }));
}

/** Pure audio-time selection: seeking never queues or restarts an animation. */
export function visualFrameAt(
  windows: VisualSceneWindow[],
  seconds: number,
  reducedMotion = false,
): VisualFrame {
  if (!windows.length || seconds < windows[0]!.revealAt) return { kind: "opening", index: 0 };
  let index = windows.findLastIndex((window) => window.revealAt <= seconds);
  // Include the brief overlap after the next scene starts, so it appears underneath the fading old one.
  if (!reducedMotion && index > 0 && seconds < windows[index]!.revealAt + 0.12) index--;
  const current = windows[index]!;
  const next = windows[index + 1];
  if (!reducedMotion && next) {
    const gap = next.revealAt - current.finishedAt;
    if (gap >= 0.8) {
      const duration = Math.min(1.2, gap);
      const start = next.revealAt - duration;
      const end = next.revealAt + 0.12;
      if (seconds >= start && seconds < end) {
        return {
          kind: "transition",
          index,
          next: index + 1,
          progress: (seconds - start) / (end - start),
        };
      }
    }
  }
  // Short or absent gaps switch directly without an eraser or extra audio time.
  return { kind: "scene", index: windows.findLastIndex((window) => window.revealAt <= seconds) };
}
