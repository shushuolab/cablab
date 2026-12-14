import assert from "node:assert/strict";
import { test } from "node:test";
import { compileTestModule } from "./helpers/vm-module.mjs";

function harness(blocked = false) {
  const saved = new Map();
  const module = { exports: {} };
  compileTestModule(new URL("../src/utils/currentGoal.ts", import.meta.url), {
    target: "ES5",
  }).runInNewContext({
    module,
    exports: module.exports,
    localStorage: {
      getItem(key) {
        if (blocked) throw Error("storage blocked");
        return saved.get(key) ?? null;
      },
      setItem(key, value) {
        if (blocked) throw Error("storage blocked");
        saved.set(key, value);
      },
    },
  });
  return module.exports;
}
const item = (id, pendingCount, loadError) => ({ outline: { id }, pendingCount, loadError });

test("remembered completed goal wins over another goal with pending learning", () => {
  const { rememberCurrentGoal, readCurrentGoal, resolveCurrentGoal } = harness();
  rememberCurrentGoal("alice", "completed");
  const selected = readCurrentGoal("alice");
  assert.equal(
    resolveCurrentGoal([item("pending", 12), item("completed", 0)], selected).outline.id,
    "completed",
  );
});

test("selection is scoped by account and can be restored after reopening", () => {
  const storage = harness();
  storage.rememberCurrentGoal("alice", "english");
  storage.rememberCurrentGoal("bob", "python");
  assert.equal(storage.readCurrentGoal("alice"), "english");
  assert.equal(storage.readCurrentGoal("bob"), "python");
  assert.equal(storage.readCurrentGoal("new-user"), null);
});

test("missing goals fall back to a usable pending goal, then the first goal", () => {
  const { resolveCurrentGoal } = harness();
  const goals = [item("failed", 0, "offline"), item("completed", 0), item("pending", 5)];
  assert.equal(resolveCurrentGoal(goals, "deleted").outline.id, "pending");
  assert.equal(resolveCurrentGoal(goals.slice(0, 2), null).outline.id, "failed");
  assert.equal(resolveCurrentGoal([], "deleted"), undefined);
  assert.equal(resolveCurrentGoal(goals, "failed").outline.id, "failed");
});

test("storage restrictions do not prevent in-session selection or rendering", () => {
  const storage = harness(true);
  assert.doesNotThrow(() => storage.rememberCurrentGoal("alice", "english"));
  assert.equal(storage.readCurrentGoal("alice"), null);
  assert.equal(storage.resolveCurrentGoal([item("english", 2)], "english").outline.id, "english");
});
