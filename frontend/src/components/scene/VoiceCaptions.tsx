import { useLayoutEffect, useRef } from "react";
import { getReadingRect, voiceCaptionFrame } from "@/utils/speechTimeline";
import type { TimedSentence } from "@/utils/speechTimeline";

/** Three fixed lines above the companion. Only the latest reply enters this viewport. */
export default function VoiceCaptions({
  active,
  preparing,
  replyKey,
  sentences,
  getTime,
  fallbackText,
}: {
  active: boolean;
  preparing: boolean;
  replyKey: number;
  sentences: TimedSentence[];
  getTime: () => number | null;
  fallbackText: string;
}) {
  const viewport = useRef<HTMLDivElement>(null);
  const line = useRef<HTMLParagraphElement>(null);
  const before = useRef<HTMLSpanElement>(null);
  const fill = useRef<HTMLSpanElement>(null);
  const rest = useRef<HTMLSpanElement>(null);
  const last = useRef({ key: -1, before: "", text: "", count: -1, spoken: false, target: -1 });

  useLayoutEffect(() => {
    let frame = 0;
    const container = viewport.current;
    if (!container) return;
    const changed = last.current.key !== replyKey;
    if (changed) {
      last.current = { key: replyKey, before: "", text: "", count: -1, spoken: false, target: -1 };
      if (before.current) before.current.textContent = "";
      container.scrollTo({ top: 0, behavior: "instant" });
    }
    const render = (prefix: string, text: string, count: number, following: boolean) => {
      if (!before.current || !fill.current || !rest.current || !line.current) return;
      if (container.dataset.following !== String(following))
        container.dataset.following = String(following);
      if (prefix !== last.current.before) before.current.textContent = prefix ? `${prefix}\n` : "";
      if (text !== last.current.text || count !== last.current.count) {
        fill.current.textContent = text.slice(0, count);
        rest.current.textContent = text.slice(count);
      }
      Object.assign(last.current, { before: prefix, text, count });
      const empty = String(!prefix && !text);
      if (container.dataset.empty !== empty) container.dataset.empty = empty;
      if (!following) return;
      const reading = getReadingRect(line.current);
      const bounds = container.getBoundingClientRect();
      const target = Math.max(0, container.scrollTop + reading.bottom - bounds.bottom + 2);
      if (Math.abs(target - last.current.target) > 2) {
        const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
        container.scrollTo({
          top: target,
          behavior:
            reduce || Math.abs(target - container.scrollTop) > bounds.height ? "instant" : "smooth",
        });
        last.current.target = target;
      }
    };
    const tick = () => {
      const time = getTime();
      const current = time === null ? null : voiceCaptionFrame(sentences, time);
      if (active) {
        if (current) {
          last.current.spoken = true;
          render(current.before, current.text, current.count, true);
        } else {
          render("", "", 0, false);
        }
      } else if (preparing) {
        if (changed || last.current.count === -1) render("", "", 0, false);
      } else if (last.current.spoken) {
        const final = current ?? last.current;
        render(final.before, final.text, final.text.length, false);
      } else {
        render("", fallbackText, fallbackText.length, false);
        if (!changed) container.scrollTop = container.scrollHeight;
      }
      if (active) frame = requestAnimationFrame(tick);
    };
    tick();
    return () => cancelAnimationFrame(frame);
  }, [active, preparing, replyKey, sentences, getTime, fallbackText]);

  return (
    <div
      className="flow-current-question flow-captions"
      ref={viewport}
      aria-label="伙伴的最新答复"
      aria-live="off"
      tabIndex={0}
    >
      <p className="flow-caption-line" ref={line}>
        <span className="sent-before" ref={before} />
        <span className="sent-fill" ref={fill} />
        <span className="sent-rest" ref={rest} />
      </p>
    </div>
  );
}
