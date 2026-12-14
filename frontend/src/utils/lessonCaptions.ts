import type { TimelineBeat } from "@/services/easyLesson";
import type { TimedSentence } from "@/utils/speechTimeline";

/** Same beat/sentence anchors as the transcript; hold during a beat's short pauses, hide during jingles. */
export function lessonCaptionAtTime(
  timeline: TimelineBeat[] | null,
  time: number,
): TimedSentence | null {
  if (!Number.isFinite(time)) return null;
  const beat = timeline?.findLast((item) => item.start <= time);
  if (!beat || time >= beat.end) return null;
  if (!beat.sentences.length) return beat;
  return beat.sentences.findLast((item) => item.start <= time) ?? null;
}
