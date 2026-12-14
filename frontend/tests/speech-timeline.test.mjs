import assert from "node:assert/strict";
import { test } from "node:test";
import { compileTestModule } from "./helpers/vm-module.mjs";

const exports = {};
compileTestModule(new URL("../src/utils/speechTimeline.ts", import.meta.url), {
  target: "ES2023",
}).runInNewContext({ exports });
const { upsertTimedSentence, sentenceAtTime, playedCharacterCount, voiceCaptionFrame } = exports;

test("late and corrected sentences are sorted and deduplicated without dropping previous text", () => {
  let sentences = upsertTimedSentence([], { text: "第二句", start: 2, end: 4 });
  sentences = upsertTimedSentence(sentences, { text: "第一句", start: 0, end: 1.5 });
  assert.equal(sentences.map((s) => s.text).join("/"), "第一句/第二句");
  assert.equal(upsertTimedSentence(sentences, { text: "第二句", start: 2, end: 4 }), sentences);
  sentences = upsertTimedSentence(sentences, { text: "修正后的第一句", start: 0, end: 1.8 });
  assert.equal(sentences.length, 2);
  assert.equal(sentenceAtTime(sentences, 1.9).text, "修正后的第一句");
  assert.equal(sentenceAtTime(sentences, 2).text, "第二句");
});

test("invalid timing messages cannot replace valid subtitles", () => {
  const original = [{ text: "有效字幕", start: 0, end: 1 }];
  for (const value of [
    null,
    {},
    "text",
    { text: "", start: 0, end: 1 },
    { text: "x", start: -1, end: 1 },
    { text: "x", start: 0, end: Infinity },
    { text: "x", start: NaN, end: 1 },
    { text: "x", start: 2, end: 1 },
  ]) {
    assert.equal(upsertTimedSentence(original, value), original);
  }
});

test("fill is a pure function of real audio time, including pause, seek and playback-rate changes", () => {
  const text = "联合索引字段顺序";
  assert.equal(playedCharacterCount(text, 1, 3, 0), 0);
  assert.equal(playedCharacterCount(text, 1, 3, 2), 4);
  assert.equal(playedCharacterCount(text, 1, 3, 2), 4); // stalled/paused audio clock
  assert.equal(playedCharacterCount(text, 1, 3, 1.5), 2); // seek backwards
  assert.equal(playedCharacterCount(text, 1, 3, 4), 8);
  assert.equal(playedCharacterCount(text, 1, 3, NaN), 0);
});

test("fill never splits an emoji surrogate pair", () => {
  assert.equal(playedCharacterCount("你😀好", 0, 4, 2), 1);
  assert.equal(playedCharacterCount("你😀好", 0, 4, 3), 3);
});

test("missing and delayed metadata holds the last known sentence instead of predicting future words", () => {
  assert.equal(sentenceAtTime([], 1), null);
  const first = { text: "第一句", start: 0, end: 1 };
  assert.equal(sentenceAtTime([first], 3), first);
  const late = upsertTimedSentence([first], { text: "迟到的第二句", start: 1, end: 4 });
  assert.equal(sentenceAtTime(late, 3).text, "迟到的第二句");
  assert.equal(playedCharacterCount(sentenceAtTime(late, 3).text, 1, 4, 3), 4);
});

test("voice bubble accumulates only the current reply's spoken sentences and follows the audio clock", () => {
  const sentences = [
    { text: "第一句。", start: 1, end: 3 },
    { text: "第二句。", start: 4, end: 6 },
    { text: "尚未播放的结尾？", start: 7, end: 9 },
  ];
  assert.equal(voiceCaptionFrame(sentences, 0), null);
  assert.equal(voiceCaptionFrame([], 5), null);
  const frame = voiceCaptionFrame(sentences, 5);
  assert.equal(frame.before, "第一句。");
  assert.equal(frame.text, "第二句。");
  assert.equal(frame.count, 2);
  assert.ok(!JSON.stringify(frame).includes("尚未播放"));
  assert.deepEqual(voiceCaptionFrame(sentences, 5), frame); // paused audio
  assert.equal(voiceCaptionFrame(sentences, 2).before, ""); // seek back
  assert.equal(voiceCaptionFrame(sentences, 3.5).count, 4); // silence holds the last line
});

test("a new reply and late corrections do not carry previous reply text into the bubble", () => {
  const previous = [{ text: "上一轮内容。", start: 0, end: 3 }];
  assert.equal(voiceCaptionFrame(previous, 2).text, "上一轮内容。");
  let next = upsertTimedSentence([], { text: "新回答第二句。", start: 3, end: 5 });
  next = upsertTimedSentence(next, { text: "新回答第一句。", start: 0, end: 2 });
  next = upsertTimedSentence(next, { text: "修正的第一句。", start: 0, end: 2.5 });
  assert.equal(voiceCaptionFrame(next, 4).before, "修正的第一句。");
  assert.ok(!JSON.stringify(voiceCaptionFrame(next, 4)).includes("上一轮"));
});
