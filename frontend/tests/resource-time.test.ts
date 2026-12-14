import assert from "node:assert/strict";
import test, { beforeEach } from "node:test";
import { formatResourceTime } from "../src/utils/timeFormat.ts";

const now = Date.parse("2026-11-14T12:00:00+08:00");
const minute = 60_000;
const hour = 60 * minute;
const day = 24 * hour;
const ago = (elapsed: number) => new Date(now - elapsed).toISOString();

beforeEach((context) => {
  const previousTimeZone = process.env.TZ;
  process.env.TZ = "Asia/Shanghai";
  context.after(() => {
    if (previousTimeZone === undefined) delete process.env.TZ;
    else process.env.TZ = previousTimeZone;
  });
});

test("resource ages cross minute, hour, day and week boundaries without rounding up", () => {
  for (const [elapsed, expected] of [
    [0, "刚刚"],
    [minute - 1, "刚刚"],
    [minute, "1分钟前"],
    [hour - 1, "59分钟前"],
    [hour, "1小时前"],
    [5 * hour, "5小时前"],
    [day - 1, "23小时前"],
    [day, "1天前"],
    [2 * day, "2天前"],
    [7 * day - 1, "6天前"],
    [7 * day, "一周前"],
    [14 * day - 1, "一周前"],
    [14 * day, "2周前"],
    [28 * day - 1, "3周前"],
    [28 * day, "10月17日"],
  ] as const) {
    assert.equal(formatResourceTime(ago(elapsed), now), expected);
  }
});

test("absolute dates omit the current year and use the device time zone", () => {
  const midnightInShanghai = "2026-11-15T00:00:00+08:00";
  assert.equal(formatResourceTime("2025-01-01T00:00:00Z", now), "2025年1月1日");
  assert.equal(formatResourceTime("2026-01-01T23:30:00-05:00", now), "1月2日");
  assert.equal(formatResourceTime(midnightInShanghai, now), "11月15日");
  assert.equal(formatResourceTime("2027-01-01T00:00:00+08:00", now), "2027年1月1日");
  assert.equal(
    formatResourceTime("2026-11-01T00:00:00+08:00", Date.parse("2026-12-31T16:01:00Z")),
    "2026年11月1日",
  );

  process.env.TZ = "UTC";
  assert.equal(formatResourceTime(midnightInShanghai, now), "11月14日");
});

test("missing and invalid source dates are hidden", () => {
  for (const date of [null, undefined, "", "not-a-date"]) {
    assert.equal(formatResourceTime(date, now), "");
  }
});
