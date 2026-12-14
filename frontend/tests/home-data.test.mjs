import assert from "node:assert/strict";
import { test } from "node:test";
import { compileTestModule } from "./helpers/vm-module.mjs";

const script = compileTestModule(new URL("../src/utils/homeCache.ts", import.meta.url), {
  target: "ES5",
});
function loader({
  statsFail = false,
  planFail = false,
  missingPlan = false,
  queueFail = false,
  todayFail = false,
} = {}) {
  const module = { exports: {} };
  const goals = [
    { id: "goal-a", status: "active" },
    { id: "goal-b", status: "active" },
    { id: "paused", status: "paused" },
  ];
  const stubs = {
    "@/services/stats": {
      async getDashboardStats() {
        if (statsFail) throw Error("offline");
        return { today_completed_count: 6 };
      },
      async getPlanTodayStats() {
        if (todayFail) throw Error("offline");
        return { answered: 6, today_session_id: "session" };
      },
    },
    "@/services/outline": {
      async listOutlines() {
        return goals;
      },
    },
    "@/services/plan": {
      async getPlanForOutline(id) {
        if (id === "goal-a" && planFail) throw Error("offline");
        return id === "goal-a" && missingPlan ? null : { id: `${id}-plan` };
      },
      async getDailyQueue(id) {
        if (id === "goal-a-plan" && queueFail) throw Error("offline");
        return {
          total: 2,
          queue: [{ is_new: true }, { is_new: false }],
          remaining_minutes: 3,
          estimated_minutes: 4,
        };
      },
    },
  };
  script.runInNewContext({
    module,
    exports: module.exports,
    require(name) {
      assert.ok(stubs[name], `unexpected dependency ${name}`);
      return stubs[name];
    },
  });
  return module.exports.refreshHomeData;
}

test("queue failure retains the goal and marks its state unknown instead of completed", async () => {
  const result = await loader({ queueFail: true })();
  assert.equal(result.outlines.length, 2);
  assert.ok(result.outlines[0].loadError);
  assert.equal(result.outlines[0].todayStats.answered, 6);
  assert.equal(result.outlines[1].pendingCount, 2);
});

test("missing or failed plan stays visible with a retry state", async () => {
  for (const options of [{ planFail: true }, { missingPlan: true }]) {
    const result = await loader(options)();
    assert.equal(result.outlines[0].outline.id, "goal-a");
    assert.ok(result.outlines[0].loadError);
    assert.equal(result.outlines[0].hasPlan, false);
  }
});

test("dashboard statistics failure does not hide goals or turn them into a first-use empty state", async () => {
  const result = await loader({ statsFail: true })();
  assert.equal(result.stats, null);
  assert.equal(result.outlines.length, 2);
  assert.equal(result.outlines[0].dailyOverview.new_count, 1);
  assert.equal(result.outlines[0].dailyOverview.review_count, 1);
});

test("today statistics failure preserves the real queue and never invents an answered count", async () => {
  const result = await loader({ todayFail: true })();
  assert.equal(result.outlines[0].pendingCount, 2);
  assert.equal(result.outlines[0].todayStats, undefined);
  assert.equal(result.outlines[0].todaySessionId, undefined);
  assert.equal(result.outlines[0].dailyOverview.estimated_minutes, 4);
});
