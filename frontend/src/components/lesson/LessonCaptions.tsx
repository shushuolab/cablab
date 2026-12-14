import { useLayoutEffect, useRef } from "react";
import type { TimelineBeat } from "@/services/easyLesson";
import { getPlayerTime, useLessonPlayerStore } from "@/stores/lessonPlayer";
import { lessonCaptionAtTime } from "@/utils/lessonCaptions";

/** Whole-sentence captions using the transcript's audio timeline. */
export default function LessonCaptions({
  timeline,
  enabled,
  active,
}: {
  timeline: TimelineBeat[] | null;
  enabled: boolean;
  active: boolean;
}) {
  const viewport = useRef<HTMLDivElement>(null);
  const line = useRef<HTMLParagraphElement>(null);

  useLayoutEffect(() => {
    let raf = 0;
    let lastText: string | undefined;
    let lastStart = -1;
    let lastVisible: boolean | undefined;
    const render = () => {
      raf = 0;
      const container = viewport.current;
      const element = line.current;
      if (!container || !element || !active || document.hidden) return;
      const time = getPlayerTime() ?? useLessonPlayerStore.getState().currentTime;
      const ended = useLessonPlayerStore.getState().playbackEnded;
      const sentence = enabled && !ended ? lessonCaptionAtTime(timeline, time) : null;
      if (!!sentence !== lastVisible) {
        container.dataset.empty = String(!sentence);
        container.setAttribute("aria-hidden", String(!sentence));
        lastVisible = !!sentence;
      }
      const text = sentence?.text ?? "";
      const changed = text !== lastText || (sentence?.start ?? -1) !== lastStart;
      if (changed) {
        element.textContent = text;
        container.scrollTop = 0;
        lastText = text;
        lastStart = sentence?.start ?? -1;
      }
      if (enabled && useLessonPlayerStore.getState().isPlaying) raf = requestAnimationFrame(render);
    };
    const refresh = () => {
      cancelAnimationFrame(raf);
      render();
    };
    const unsubscribe = useLessonPlayerStore.subscribe(() => {
      if (!raf) render();
    });
    document.addEventListener("visibilitychange", refresh);
    render();
    return () => {
      cancelAnimationFrame(raf);
      unsubscribe();
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [timeline, enabled, active]);

  return (
    <div
      className="lesson-visual-captions"
      ref={viewport}
      data-empty="true"
      aria-label="同步字幕"
      aria-live="off"
    >
      <p ref={line} />
    </div>
  );
}
