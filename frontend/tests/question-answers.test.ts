import test from "node:test";
import assert from "node:assert/strict";
import {
  answerComplete,
  formatQuestionAnswer,
  readQuestionDraft,
  saveQuestionDraft,
  clearQuestionDraft,
} from "../src/utils/questionAnswers.ts";
import type { QuestionContent } from "../src/types/session.ts";

const content: QuestionContent = {
  stem: "安排流程",
  items: [
    { id: "a", text: "准备" },
    { id: "b", text: "执行" },
    { id: "c", text: "检查" },
  ],
  categories: [
    { id: "x", text: "开始" },
    { id: "y", text: "后续" },
  ],
  segments: [{ id: "s", text: "错误推论" }],
  corrections: [{ id: "r", text: "正确修正" }],
};
test("complete answers require exact membership and uniqueness", () => {
  assert.ok(answerComplete("sequence", content, ["a", "b", "c"]));
  for (const answer of [
    ["a", "b"],
    ["a", "a", "b"],
    ["a", "b", "x"],
  ])
    assert.equal(answerComplete("sequence", content, answer), false);
  assert.ok(answerComplete("classification", content, { c: "y", a: "x", b: "y" }));
  assert.equal(answerComplete("classification", content, { a: "x", b: "other", c: "y" }), false);
  assert.equal(answerComplete("locate_correct", content, { segment_id: "s" }), false);
  assert.ok(answerComplete("locate_correct", content, { segment_id: "s", option_id: "r" }));
});
test("structured answers display content instead of IDs or JSON", () => {
  assert.equal(formatQuestionAnswer("sequence", content, ["a", "b"]), "准备 → 执行");
  assert.equal(
    formatQuestionAnswer("classification", content, { a: "x", b: "y", c: "y" }),
    "准备：开始；执行：后续；检查：后续",
  );
  assert.equal(
    formatQuestionAnswer("locate_correct", content, { segment_id: "s", option_id: "r" }),
    "错误推论 → 正确修正",
  );
  assert.equal(formatQuestionAnswer("sequence", content, null), "未作答");
});
test("drafts restore partial answers, isolate users and reject stale membership", () => {
  const values = new Map<string, string>();
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    value: {
      getItem: (k: string) => values.get(k) ?? null,
      setItem: (k: string, v: string) => values.set(k, v),
      removeItem: (k: string) => values.delete(k),
    },
  });
  saveQuestionDraft("u", "s", "q", ["a"]);
  assert.deepEqual(readQuestionDraft("u", "s", "q", "sequence", content), ["a"]);
  assert.deepEqual(readQuestionDraft("other", "s", "q", "sequence", content), []);
  saveQuestionDraft("u", "s", "q", ["old"]);
  assert.deepEqual(readQuestionDraft("u", "s", "q", "sequence", content), []);
  saveQuestionDraft("u", "s", "q", { segment_id: "s" });
  assert.deepEqual(readQuestionDraft("u", "s", "q", "locate_correct", content), {
    segment_id: "s",
  });
  clearQuestionDraft("u", "s", "q");
  assert.equal(values.size, 0);
});
