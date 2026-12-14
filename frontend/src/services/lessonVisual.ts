import { Capacitor, registerPlugin } from "@capacitor/core";
import api from "./api";
import { clearCachedVisual, getCachedVisualAsset, storeVisualAsset } from "@/utils/audioCache";

export type LessonVisualAction = "sketch" | "wipe" | "fade";

export interface PenMotion {
  points: [number, number][];
  width: number;
  draw: boolean;
  start: number;
  end: number;
}

export interface LessonVisualPart {
  image_url?: string;
  name: string;
  action: LessonVisualAction;
  bounds: [number, number, number, number];
  focus_bounds: [number, number, number, number];
  mask: string;
  motion: PenMotion[];
  start: number;
  end: number;
  direction: "top_to_bottom" | "left_to_right";
  has_hand: boolean;
  fallback_pixels: number;
  fallback_ratio: number;
}

export interface LessonVisualScene {
  scene_id: string;
  start: number;
  end: number;
  width: number;
  height: number;
  visual_goal: string;
  image_url: string;
  parts: (LessonVisualPart & { mask_url: string })[];
}

export interface LessonVisualResponse {
  status: string;
  progress: string | null;
  error: string | null;
  manifest: { version: number; revision?: string; scenes: LessonVisualScene[] } | null;
}

export const getLessonVisual = (id: string, signal?: AbortSignal) =>
  api.get(`easy-lessons/${id}/visual`, { signal }).json<LessonVisualResponse>();

export const retryLessonVisual = async (id: string) => {
  const result = await api.post(`easy-lessons/${id}/visual/retry`).json();
  await clearCachedVisual(id);
  return result;
};

export async function getVisualAsset(path: string, signal: AbortSignal): Promise<Blob> {
  signal.throwIfAborted();
  const lessonId = /^easy-lessons\/([0-9a-f-]{36})\/visual\/assets\/[0-9a-f]{24}$/i.exec(path)?.[1];
  const cached = lessonId ? await getCachedVisualAsset(lessonId, path) : null;
  signal.throwIfAborted();
  if (cached) return cached;
  const blob = await api.get(path, { signal }).blob();
  if (lessonId && !signal.aborted) await storeVisualAsset(lessonId, path, blob);
  signal.throwIfAborted();
  return blob;
}

const display = registerPlugin<{ setFullscreen(options: { enabled: boolean }): Promise<void> }>(
  "LessonDisplay",
);

export async function setLessonFullscreen(enabled: boolean, element?: HTMLElement) {
  if (Capacitor.isNativePlatform()) {
    await display.setFullscreen({ enabled });
    return;
  }
  if (enabled) {
    if (element?.requestFullscreen) await element.requestFullscreen();
    const orientation = screen.orientation as ScreenOrientation & {
      lock?: (value: string) => Promise<void>;
    };
    await orientation.lock?.("landscape").catch(() => undefined);
  } else {
    screen.orientation?.unlock?.();
    if (document.fullscreenElement) await document.exitFullscreen();
  }
}

export const cancelLessonVisual = async (id: string) => {
  const result = await api.post(`easy-lessons/${id}/visual/cancel`).json();
  await clearCachedVisual(id);
  return result;
};
