import assert from "node:assert/strict";
import test, { type TestContext } from "node:test";
import {
  addInterval,
  clearCoverage,
  coveredSeconds,
  loadCoverage,
  requiredRatio,
  saveCoverage,
} from "../src/utils/listenCoverage.ts";

const day = 86_400_000;
const now = Date.UTC(2026, 10, 24, 12);

function withStorage(context: TestContext) {
  const values = new Map<string, string>();
  const storage = {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value),
    removeItem: (key: string) => values.delete(key),
    key: (index: number) => [...values.keys()][index] ?? null,
    get length() {
      return values.size;
    },
  };
  const previous = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  Object.defineProperty(globalThis, "localStorage", { configurable: true, value: storage });
  context.after(() => {
    if (previous) Object.defineProperty(globalThis, "localStorage", previous);
    else Reflect.deleteProperty(globalThis, "localStorage");
  });
  context.mock.method(Date, "now", () => now);
  return storage;
}

test("重听、插入和跨段重叠只累计实际播放区间的并集", () => {
  const intervals: [number, number][] = [
    [0, 40],
    [60, 90],
  ];
  addInterval(intervals, 10, 15);
  addInterval(intervals, 50, 55);
  addInterval(intervals, 39, 62);
  addInterval(intervals, 120, 130);
  addInterval(intervals, 90, 95);
  addInterval(intervals, 100, 100);
  addInterval(intervals, NaN, 100);
  addInterval(intervals, 145, Infinity);
  assert.deepEqual(intervals, [
    [0, 95],
    [120, 130],
  ]);
  assert.equal(coveredSeconds(intervals), 105);
});

test("不同长度的课堂采用可预期的听完阈值", () => {
  assert.equal(requiredRatio(180), 0.95);
  assert.equal(requiredRatio(300), 0.95);
  assert.ok(Math.abs(requiredRatio(600) - 0.925) < 1e-12);
  assert.equal(requiredRatio(900), 0.9);
  assert.equal(requiredRatio(1800), 0.9);
});

test("课堂进度跨会话恢复，重新听时不会误读为另一节课的记录", (context) => {
  withStorage(context);
  const checkpoint = loadCoverage("lesson-a");
  addInterval(checkpoint.intervals, 20, 90);
  checkpoint.reported = true;
  saveCoverage(checkpoint);
  assert.deepEqual(loadCoverage("lesson-a"), {
    lessonId: "lesson-a",
    intervals: [[20, 90]],
    reported: true,
    updatedAt: now,
  });
  assert.deepEqual(loadCoverage("lesson-b").intervals, []);
  clearCoverage("lesson-a");
  assert.equal(loadCoverage("lesson-a").reported, false);
});

test("惰性清理只删除过期课堂记录，并限制清理频率", (context) => {
  const storage = withStorage(context);
  storage.setItem(
    "lesson_coverage:expired",
    JSON.stringify({ intervals: [[0, 10]], updatedAt: now - 8 * day }),
  );
  storage.setItem(
    "lesson_coverage:recent",
    JSON.stringify({ intervals: [[40, 80]], updatedAt: now - 6 * day }),
  );
  storage.setItem("unrelated_setting", JSON.stringify({ updatedAt: now - 9 * day }));
  saveCoverage(loadCoverage("current"));
  assert.equal(storage.getItem("lesson_coverage:expired"), null);
  assert.notEqual(storage.getItem("lesson_coverage:recent"), null);
  assert.notEqual(storage.getItem("unrelated_setting"), null);
  storage.setItem("lesson_coverage:next-expired", JSON.stringify({ updatedAt: now - 8 * day }));
  saveCoverage(loadCoverage("current"));
  assert.notEqual(storage.getItem("lesson_coverage:next-expired"), null);
});

test("残缺与损坏记录可以恢复，存储异常不会中断播放", (context) => {
  const storage = withStorage(context);
  storage.setItem(
    "lesson_coverage:partial",
    JSON.stringify({ intervals: [[1, 10], [12], false], reported: 1 }),
  );
  storage.setItem("lesson_coverage:corrupt", "{");
  assert.deepEqual(loadCoverage("partial"), {
    lessonId: "partial",
    intervals: [[1, 10]],
    reported: false,
    updatedAt: now,
  });
  assert.deepEqual(loadCoverage("corrupt").intervals, []);
  const unavailable = () => {
    throw new Error("storage unavailable");
  };
  context.mock.method(storage, "getItem", unavailable);
  context.mock.method(storage, "setItem", unavailable);
  context.mock.method(storage, "removeItem", unavailable);
  assert.doesNotThrow(() => saveCoverage(loadCoverage("partial")));
  assert.doesNotThrow(() => clearCoverage("partial"));
});
