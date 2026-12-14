/** Sentence times are seconds on the audio clock, shared by lessons and voice chat. */
export interface TimedSentence {
  text: string;
  start: number;
  end: number;
}

export function upsertTimedSentence(sentences: TimedSentence[], value: unknown): TimedSentence[] {
  if (!value || typeof value !== "object") return sentences;
  const sentence = value as Partial<TimedSentence>;
  if (
    typeof sentence.text !== "string" ||
    !sentence.text.trim() ||
    typeof sentence.start !== "number" ||
    !Number.isFinite(sentence.start) ||
    sentence.start < 0 ||
    typeof sentence.end !== "number" ||
    !Number.isFinite(sentence.end) ||
    sentence.end <= sentence.start
  )
    return sentences;
  const normalized: TimedSentence = {
    text: sentence.text.trim(),
    start: sentence.start,
    end: sentence.end,
  };
  const previous = sentences.find((item) => item.start === normalized.start);
  if (previous?.text === normalized.text && previous.end === normalized.end) return sentences;
  return [...sentences.filter((item) => item.start !== normalized.start), normalized].sort(
    (a, b) => a.start - b.start,
  );
}

/** Keep the last known sentence during silence or late metadata; never invent a timestamp. */
export function sentenceAtTime(sentences: TimedSentence[], time: number): TimedSentence | null {
  if (!Number.isFinite(time) || !sentences.length) return null;
  return sentences.findLast((sentence) => sentence.start <= time) ?? sentences[0] ?? null;
}

export function playedCharacterCount(
  text: string,
  start: number,
  end: number,
  time: number,
): number {
  if (!Number.isFinite(time)) return 0;
  const fraction =
    Number.isFinite(start) && Number.isFinite(end) && end > start
      ? Math.min(1, Math.max(0, (time - start) / (end - start)))
      : 1;
  let count = Math.floor(fraction * text.length);
  // Keep emoji/surrogate pairs intact at the color boundary.
  if (
    count > 0 &&
    count < text.length &&
    /[\uD800-\uDBFF]/.test(text[count - 1]!) &&
    /[\uDC00-\uDFFF]/.test(text[count]!)
  )
    count--;
  return count;
}

/** A current reply grows on the audio clock; future sentences never enter the viewport. */
export function voiceCaptionFrame(sentences: TimedSentence[], time: number) {
  const sentence = sentenceAtTime(sentences, time);
  if (!sentence || time < sentence.start) return null;
  return {
    before: sentences
      .filter((item) => item.start < sentence.start)
      .map((item) => item.text)
      .join("\n"),
    text: sentence.text,
    count: playedCharacterCount(sentence.text, sentence.start, sentence.end, time),
  };
}

/** Character at the reading boundary, including within a wrapped long sentence. */
export function getReadingRect(el: HTMLElement): DOMRect {
  const fill = el.querySelector(".sent-fill");
  const rest = el.querySelector(".sent-rest");
  const node = fill?.firstChild?.textContent ? fill.firstChild : rest?.firstChild;
  if (!node || !node.textContent) return el.getBoundingClientRect();
  const range = document.createRange();
  const offset = node === fill?.firstChild ? Math.max(0, node.textContent.length - 1) : 0;
  range.setStart(node, offset);
  range.setEnd(node, offset + 1);
  return range.getBoundingClientRect();
}
