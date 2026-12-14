import assert from "node:assert/strict";
import test from "node:test";
import { lessonCaptionAtTime } from "../src/utils/lessonCaptions.ts";

const timeline = [
  {
    text: "先复制。再修改。",
    start: 3,
    end: 15,
    sentences: [
      { text: "先复制。", start: 3.2, end: 7 },
      { text: "再修改。", start: 8, end: 14.5 },
    ],
  },
  { text: "旧课堂只有段落时间戳，也能同步播放。", start: 20, end: 30, sentences: [] },
];

test("captions use the actual sentence anchors and do not reveal the next sentence early", () => {
  assert.equal(lessonCaptionAtTime(timeline, 3), null);
  assert.equal(lessonCaptionAtTime(timeline, 3.2), timeline[0]!.sentences[0]);
  assert.equal(lessonCaptionAtTime(timeline, 7.5), timeline[0]!.sentences[0]);
  assert.equal(lessonCaptionAtTime(timeline, 8), timeline[0]!.sentences[1]);
});

test("intro, inter-section music, outro and absent metadata never show invented subtitles", () => {
  for (const time of [0, 15, 18, 30, 40, NaN])
    assert.equal(lessonCaptionAtTime(timeline, time), null);
  assert.equal(lessonCaptionAtTime(null, 5), null);
  assert.equal(lessonCaptionAtTime([], 5), null);
});

test("paragraph-only timestamps reuse the transcript fallback without inventing sentence times", () => {
  const paragraph = lessonCaptionAtTime(timeline, 25)!;
  assert.equal(paragraph, timeline[1]);
  assert.equal(paragraph.text, timeline[1]!.text);
});

test("whole sentences stay stable until the next anchor, including pause and reverse seeks", () => {
  const sample = (time: number) => lessonCaptionAtTime(timeline, time)?.text ?? null;
  const paused = sample(5);
  assert.deepEqual(sample(5), paused);
  assert.deepEqual(sample(6), paused);
  assert.equal(sample(10), "再修改。");
  assert.deepEqual(sample(5), paused);
  assert.equal(sample(18), null);
});
