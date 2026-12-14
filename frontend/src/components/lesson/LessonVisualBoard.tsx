import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { LessonVisualScene } from "@/services/lessonVisual";
import { getPlayerTime, useLessonPlayerStore } from "@/stores/lessonPlayer";
import { lessonDrawingTools } from "@/utils/lessonDrawingTools";
import {
  fitFrame,
  loadAnimationImage,
  LessonVisualRenderer,
  LessonVisualTransitionRenderer,
} from "@/utils/lessonVisualRenderer";
import { visualFrameAt, visualSceneWindows } from "@/utils/lessonVisualTimeline";

interface SceneMedia {
  abort: AbortController;
  urls: string[];
  canvas: HTMLCanvasElement;
  renderer?: LessonVisualRenderer;
  error?: boolean;
}

export default function LessonVisualBoard({
  scenes,
  title,
  domain,
  active,
  loadAsset,
}: {
  scenes: LessonVisualScene[];
  title: string;
  domain: string;
  active: boolean;
  loadAsset: (path: string, signal: AbortSignal) => Promise<Blob>;
}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const cover = useRef<HTMLDivElement>(null);
  const loading = useRef<HTMLSpanElement>(null);
  const activeRef = useRef(active);
  const refresh = useRef<(() => void) | null>(null);
  const windows = useMemo(() => visualSceneWindows(scenes), [scenes]);
  const [error, setError] = useState(false);
  useLayoutEffect(() => {
    activeRef.current = active;
    refresh.current?.();
  }, [active]);

  useEffect(() => {
    const output = canvas.current;
    if (!output || !windows.length) return;
    const ctx = output.getContext("2d");
    if (!ctx) return;
    output.width = windows[0]!.scene.width;
    output.height = windows[0]!.scene.height;
    const cache = new Map<number, SceneMedia>();
    const transition = new LessonVisualTransitionRenderer();
    const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
    const tools = Promise.all([
      loadAnimationImage(lessonDrawingTools.hand.url),
      loadAnimationImage(lessonDrawingTools.eraser.url),
    ]);
    // Attach a rejection handler immediately, including when leaving before a scene finishes loading.
    void tools.catch(() => undefined);
    let eraser: HTMLImageElement | undefined;
    let disposed = false;
    let raf = 0;
    let painted = false;
    let lastScene = -1;
    let reportedError = false;
    const canPaint = () => !disposed && activeRef.current && !document.hidden;
    const release = (media: SceneMedia) => {
      media.abort.abort();
      media.urls.forEach((url) => URL.revokeObjectURL(url));
      media.canvas.width = media.canvas.height = 0;
    };
    const ensure = (index: number) => {
      if (!windows[index] || cache.has(index)) return;
      const scene = windows[index]!.scene;
      const media: SceneMedia = {
        abort: new AbortController(),
        urls: [],
        canvas: document.createElement("canvas"),
      };
      cache.set(index, media);
      const load = async (path: string) => {
        const blob = await loadAsset(path, media.abort.signal);
        media.abort.signal.throwIfAborted();
        const url = URL.createObjectURL(blob);
        media.urls.push(url);
        return loadAnimationImage(url);
      };
      void Promise.all([
        load(scene.image_url),
        Promise.all(scene.parts.map((part) => load(part.mask_url))),
        tools,
        Promise.all(
          scene.parts.map((part) =>
            part.image_url ? load(part.image_url) : Promise.resolve(null),
          ),
        ),
      ])
        .then(([image, masks, [hand, loadedEraser], layers]) => {
          if (disposed || media.abort.signal.aborted) return;
          eraser = loadedEraser;
          media.renderer = new LessonVisualRenderer(
            media.canvas,
            image,
            scene.parts,
            masks,
            hand,
            layers.some(Boolean) ? layers.map((layer) => layer ?? image) : undefined,
          );
          if (canPaint() && !raf) render();
        })
        .catch(() => {
          if (disposed || media.abort.signal.aborted) return;
          release(media);
          media.error = true;
          if (canPaint() && !raf) render();
        });
    };

    const render = () => {
      raf = 0;
      if (!canPaint()) return;
      const seconds = getPlayerTime() ?? useLessonPlayerStore.getState().currentTime;
      const frame = visualFrameAt(windows, seconds, reducedMotion.matches);
      const keep = new Set([frame.index - 1, frame.index, frame.index + 1]);
      for (const [index, media] of cache) {
        if (!keep.has(index)) {
          release(media);
          cache.delete(index);
        }
      }
      ensure(frame.index);
      ensure(frame.index + 1);
      const media = cache.get(frame.index);
      const next = frame.kind === "transition" ? cache.get(frame.next) : undefined;
      const waiting = frame.kind !== "opening" && !media?.renderer;
      const failed = !!media?.error || !!next?.error;
      if (failed !== reportedError) {
        reportedError = failed;
        setError(failed);
      }
      if (loading.current) loading.current.hidden = !(waiting && !failed);
      const showOpening = frame.kind === "opening" || (!painted && !media?.renderer);
      let coverOpacity = showOpening ? 1 : 0;
      const first = windows[0]!;
      if (!showOpening && frame.index === 0 && !reducedMotion.matches)
        coverOpacity = Math.max(0, 1 - (seconds - first.revealAt) / 0.25);
      if (cover.current) {
        cover.current.hidden = coverOpacity <= 0;
        cover.current.style.opacity = String(coverOpacity);
      }
      if (frame.kind === "opening") {
        lastScene = -1;
        output.dataset.action = "opening";
        output.dataset.handVisible = output.dataset.eraserVisible = "false";
      } else if (media?.renderer) {
        const changed = media.renderer.render(seconds);
        if (frame.kind === "transition" && next?.renderer && eraser) {
          next.renderer.render(seconds);
          transition.render(output, media.canvas, next.canvas, eraser, frame.progress);
          lastScene = -1;
        } else if (changed || lastScene !== frame.index) {
          ctx.globalAlpha = 1;
          ctx.fillStyle = "white";
          ctx.fillRect(0, 0, output.width, output.height);
          fitFrame(ctx, media.canvas, output.width, output.height);
          Object.assign(output.dataset, media.canvas.dataset, { eraserVisible: "false" });
          lastScene = frame.index;
        }
        painted = true;
      }
      if (!waiting) {
        output.dataset.sceneId = windows[frame.index]!.scene.scene_id;
        output.setAttribute("aria-label", windows[frame.index]!.scene.visual_goal);
      }
      output.dataset.phase = showOpening ? "opening" : waiting ? "loading" : frame.kind;
      if (useLessonPlayerStore.getState().isPlaying) raf = requestAnimationFrame(render);
    };
    refresh.current = () => {
      cancelAnimationFrame(raf);
      raf = 0;
      lastScene = -1;
      cache.forEach((media) => media.renderer?.invalidate());
      render();
    };
    const observer = new ResizeObserver(() => refresh.current?.());
    observer.observe(output);
    const unsubscribe = useLessonPlayerStore.subscribe(() => {
      if (canPaint() && !raf) render();
    });
    const refreshFrame = () => refresh.current?.();
    document.addEventListener("visibilitychange", refreshFrame);
    reducedMotion.addEventListener("change", refreshFrame);
    render();
    return () => {
      disposed = true;
      cancelAnimationFrame(raf);
      unsubscribe();
      observer.disconnect();
      document.removeEventListener("visibilitychange", refreshFrame);
      reducedMotion.removeEventListener("change", refreshFrame);
      cache.forEach(release);
      cache.clear();
      refresh.current = null;
    };
  }, [windows, loadAsset]);

  return (
    <>
      <canvas ref={canvas} width={768} height={432} aria-label={title} />
      <div ref={cover} className="lesson-visual-cover" aria-hidden="true">
        <div className="lesson-visual-cover-content">
          <span className="lesson-visual-cover-label">画着讲</span>
          <h2>{title}</h2>
          <span className="lesson-visual-cover-rule" />
          <p>{domain}</p>
        </div>
      </div>
      <span ref={loading} className="lesson-visual-media-status" role="status" hidden>
        正在加载画面
      </span>
      {error && (
        <p className="lesson-visual-media-status" role="alert">
          画面加载失败，请重新进入课堂
        </p>
      )}
    </>
  );
}
