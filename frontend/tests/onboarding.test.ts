import test from "node:test";
import assert from "node:assert/strict";
import { swipeDestination } from "../src/utils/onboardingSwipe.ts";
import { guidePlacement } from "../src/utils/onboardingLayout.ts";
import { chooseCandidate, GUIDE_KEYS, type GuideCandidate } from "../src/utils/onboardingState.ts";
import { handledGuides, migrateGuideProgress } from "../src/utils/onboardingProgress.ts";
import {
  getFirstRunAt,
  getRunCount,
  isFirstRun,
  markRun,
  resetAllRuns,
  resetRun,
} from "../src/utils/firstRun.ts";
import { useOnboardingStore } from "../src/stores/onboarding.ts";

function storageFixture(seed: Record<string, string> = {}) {
  const values = new Map<string, string>();
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    value: {
      getItem: (key: string) => values.get(key) ?? null,
      setItem: (key: string, value: string) => {
        values.set(key, value);
      },
      removeItem: (key: string) => {
        values.delete(key);
      },
    },
  });
  resetAllRuns();
  useOnboardingStore.setState(useOnboardingStore.getInitialState(), true);
  for (const [key, value] of Object.entries(seed)) values.set(key, value);
  return values;
}

const candidate = (token: string, overrides: Partial<GuideCandidate> = {}): GuideCandidate => ({
  token,
  id: "ask",
  route: "result-1",
  floating: true,
  priority: 10,
  ...overrides,
});

test("existing firstRun timestamps and run counts drive guide eligibility", () => {
  storageFixture({
    cablab_first_run_v1: JSON.stringify({
      [GUIDE_KEYS.preferences]: 123,
      [GUIDE_KEYS.next]: { t: 456, n: 3 },
    }),
  });
  assert.deepEqual(handledGuides(), ["preferences", "next"]);
  assert.equal(isFirstRun(GUIDE_KEYS.preferences), false);
  markRun(GUIDE_KEYS.preferences);
  assert.equal(getFirstRunAt(GUIDE_KEYS.preferences), 123);
  assert.equal(getRunCount(GUIDE_KEYS.next), 3);
});

test("legacy button navigation does not suppress swipe discovery", () => {
  storageFixture({
    cablab_first_run_v1: JSON.stringify({ "feature:first_answer_hint": { t: 123, n: 3 } }),
    cablab_onboarding_v2: JSON.stringify({ statuses: { next: "completed" } }),
  });
  migrateGuideProgress();
  assert.equal(handledGuides().includes("next"), false);
  markRun(GUIDE_KEYS.next);
  assert.equal(handledGuides().includes("next"), true);
  assert.equal(getRunCount("feature:first_answer_hint"), 3);
});

test("firstRun calls and selective resets update already-mounted guide state", () => {
  storageFixture();
  useOnboardingStore.getState().register(candidate("ask"));
  useOnboardingStore.getState().activate("ask");
  markRun(GUIDE_KEYS.ask);
  assert.equal(useOnboardingStore.getState().handled.includes("ask"), true);
  assert.equal(useOnboardingStore.getState().active, null);
  resetRun(GUIDE_KEYS.ask);
  assert.equal(useOnboardingStore.getState().handled.includes("ask"), false);
});

test("register/unregister does not consume first use; finish writes only the shared marker", () => {
  const values = storageFixture();
  const store = useOnboardingStore;
  store.getState().register(candidate("a"));
  store.getState().activate("a");
  store.getState().unregister("a");
  assert.equal(isFirstRun(GUIDE_KEYS.ask), true);
  store.getState().finish("ask");
  assert.equal(isFirstRun(GUIDE_KEYS.ask), false);
  assert.equal(store.getState().handled.includes("ask"), true);
  assert.ok(store.getState().availableAt > Date.now());
  assert.equal(typeof JSON.parse(values.get("cablab_first_run_v1")!)[GUIDE_KEYS.ask], "number");
  assert.equal(values.has("cablab_onboarding_v2"), false);
});

test("upgrading drops the welcome tour and preserves contextual hints and other device data", () => {
  const values = storageFixture({
    access_token: "keep-login",
    cablab_onboarding_progress: JSON.stringify({ introPage: 1 }),
    cablab_first_run_v1: JSON.stringify({
      "feature:onboarding_home": 100,
      [GUIDE_KEYS.voice]: 123,
      "feature:unrelated": { t: 456, n: 2 },
    }),
    cablab_onboarding_v2: JSON.stringify({
      introPage: 2,
      statuses: { intro: "dismissed", ask: "completed", player: "bad", unknown: "completed" },
    }),
  });
  migrateGuideProgress();
  assert.deepEqual(handledGuides(), ["ask", "voice"]);
  assert.equal(getFirstRunAt(GUIDE_KEYS.voice), 123);
  assert.equal(getRunCount("feature:unrelated"), 2);
  assert.equal(values.get("access_token"), "keep-login");
  assert.equal(values.has("cablab_onboarding_progress"), false);
  assert.equal(values.has("cablab_onboarding_v2"), false);
  const saved = values.get("cablab_first_run_v1")!;
  assert.equal(Object.hasOwn(JSON.parse(saved), "feature:onboarding_home"), false);
  migrateGuideProgress();
  assert.equal(values.get("cablab_first_run_v1"), saved);
});

test("blocked storage uses the shared firstRun session fallback", () => {
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    value: {
      getItem: () => {
        throw new Error("denied");
      },
      setItem: () => {
        throw new Error("denied");
      },
      removeItem: () => {
        throw new Error("denied");
      },
    },
  });
  resetAllRuns();
  migrateGuideProgress();
  useOnboardingStore.getState().finish("show-card");
  assert.equal(isFirstRun(GUIDE_KEYS["show-card"]), false);
  assert.equal(useOnboardingStore.getState().handled.includes("show-card"), true);
  resetRun(GUIDE_KEYS["show-card"]);
  assert.equal(isFirstRun(GUIDE_KEYS["show-card"]), true);
});

test("route changes clear runtime state without consuming first use", () => {
  storageFixture();
  useOnboardingStore.getState().register(candidate("ask", { group: "result-1" }));
  useOnboardingStore.getState().activate("ask");
  assert.equal(useOnboardingStore.getState().usedGroups.length, 1);
  useOnboardingStore.getState().clearRuntime();
  assert.equal(useOnboardingStore.getState().candidates.length, 0);
  assert.equal(useOnboardingStore.getState().usedGroups.length, 0);
  assert.equal(useOnboardingStore.getState().active, null);
  assert.equal(isFirstRun(GUIDE_KEYS.ask), true);
});

test("only current-page unfinished candidates compete and ask has priority", () => {
  const next = candidate("next", { id: "next", priority: 1 });
  const ask = candidate("ask", { priority: 30 });
  const stale = candidate("old", { route: "old", priority: 99 });
  assert.equal(
    chooseCandidate([next, ask, stale], [], "result-1", false, 0, 1000, [])?.token,
    "ask",
  );
  assert.equal(
    chooseCandidate([next, ask], ["ask"], "result-1", false, 0, 1000, [])?.token,
    "next",
  );
  assert.equal(chooseCandidate([stale], [], "result-1", false, 0, 1000, []), null);
});
test("business interruption and cooldown suspend teaching without completing it", () => {
  const progress: [] = [];
  assert.equal(chooseCandidate([candidate("a")], progress, "result-1", true, 0, 1000, []), null);
  assert.equal(
    chooseCandidate([candidate("a")], progress, "result-1", false, 1800, 1799, []),
    null,
  );
  assert.equal(
    chooseCandidate([candidate("a")], progress, "result-1", false, 1800, 1800, [])?.token,
    "a",
  );
  assert.deepEqual(progress, []);
});
test("a result permits one floating lesson, interrupted lesson may resume, next result is independent", () => {
  const ask = candidate("ask", { group: "result-1" });
  const next = candidate("next", { id: "next", group: "result-1" });
  assert.equal(
    chooseCandidate([next, ask], [], "result-1", false, 0, 1000, ["result-1::ask"])?.token,
    "ask",
  );
  assert.equal(chooseCandidate([next], [], "result-1", false, 0, 1000, ["result-1::ask"]), null);
  assert.equal(
    chooseCandidate([candidate("later", { group: "result-2" })], [], "result-1", false, 0, 1000, [
      "result-1::ask",
    ])?.token,
    "later",
  );
});
// Gesture and placement rules protect reading, native back gestures and visible controls.
test("swipes commit intentional horizontal movement in both directions", () => {
  assert.equal(swipeDestination(0, 3, -120, 10, 350, 360), 1);
  assert.equal(swipeDestination(1, 3, 100, 5, 400, 360), 0);
  assert.equal(swipeDestination(1, 3, -30, 2, 40, 360), 2);
});
test("reading, taps, cancelled flick intent and boundary swipes do not change pages", () => {
  assert.equal(swipeDestination(1, 3, -100, 120, 300, 360), 1);
  assert.equal(swipeDestination(1, 3, -10, 1, 10, 360), 1);
  assert.equal(swipeDestination(1, 3, -30, 1, 400, 360), 1);
  assert.equal(swipeDestination(0, 3, 150, 1, 250, 320), 0);
  assert.equal(swipeDestination(2, 3, -150, 1, 250, 320), 2);
});
test("hints beside a bottom control remain above it and inside a narrow viewport", () => {
  const placement = guidePlacement(
    { left: 14, top: 600, bottom: 644, width: 150, height: 44 },
    160,
    { left: 0, top: 0, width: 320, height: 680 },
  );
  assert.equal(placement.side, "above");
  assert.ok(placement.top + placement.height < 600);
  assert.ok(placement.left >= 16 && placement.left + placement.width <= 304);
  assert.ok(placement.arrowX >= placement.left + 24);
});
test("hint placement follows a moved visual viewport and scrolls long copy", () => {
  const placement = guidePlacement(
    { left: 30, top: 130, bottom: 170, width: 60, height: 40 },
    300,
    { left: 10, top: 100, width: 320, height: 320 },
  );
  assert.equal(placement.side, "below");
  assert.ok(placement.top >= 182);
  assert.ok(placement.top + placement.height <= 408);
  assert.ok(placement.maxHeight < 300);
  assert.ok(placement.left >= 26);
});
