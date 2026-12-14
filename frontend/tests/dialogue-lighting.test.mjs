import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { test } from "node:test";
import { compileTestModule } from "./helpers/vm-module.mjs";

const exports = {};
compileTestModule(new URL("../src/components/scene/dialogueLighting.ts", import.meta.url), {
  target: "ES2023",
}).runInNewContext({ exports });
const { dialoguePeriodAt, DIALOGUE_LIGHTING } = exports;

test("local wall-clock boundaries select morning, daytime and overnight correctly", () => {
  for (const [hour, minute, expected] of [
    [0, 0, "night"],
    [5, 59, "night"],
    [6, 0, "morning"],
    [10, 59, "morning"],
    [11, 0, "day"],
    [17, 59, "day"],
    [18, 0, "night"],
    [23, 59, "night"],
  ]) {
    assert.equal(dialoguePeriodAt(new Date(2026, 10, 14, hour, minute)), expected);
  }
});

test("a different device time zone changes the scene at the same instant", () => {
  const zone = process.env.TZ;
  try {
    process.env.TZ = "Asia/Shanghai";
    const instant = new Date("2026-11-14T03:00:00Z");
    assert.equal(dialoguePeriodAt(instant), "day");
    process.env.TZ = "America/New_York";
    assert.equal(dialoguePeriodAt(instant), "night");
  } finally {
    if (zone === undefined) delete process.env.TZ;
    else process.env.TZ = zone;
  }
});

test("every period has a bundled backdrop and the nighttime key light comes from the opposite side", () => {
  for (const lighting of Object.values(DIALOGUE_LIGHTING)) {
    assert.ok(existsSync(new URL(`../public${lighting.background}`, import.meta.url)));
  }
  assert.ok(Math.cos((DIALOGUE_LIGHTING.morning.azimuth * Math.PI) / 180) < 0);
  assert.ok(Math.cos((DIALOGUE_LIGHTING.night.azimuth * Math.PI) / 180) > 0);
  assert.ok(DIALOGUE_LIGHTING.night.fill > 0);
});
