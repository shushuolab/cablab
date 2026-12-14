import assert from "node:assert/strict";
import { test } from "node:test";
import { compileTestModule } from "./helpers/vm-module.mjs";
const script = compileTestModule(new URL("../src/stores/knowledgeCard.ts", import.meta.url));
const deferred = () => {
  let resolve;
  const promise = new Promise((done) => (resolve = done));
  return { promise, resolve };
};
function fixture({ status = "not_generated", read, generate } = {}) {
  let state;
  let gets = 0,
    generations = 0,
    nextTimer = 0;
  const timers = new Map();
  const create = () => (initializer) => {
    const set = (change) => {
      const update = typeof change === "function" ? change(state) : change;
      state = { ...state, ...update };
    };
    state = initializer(set, () => state);
    return { getState: () => state };
  };
  const api = {
    getKnowledgeCard: async () => {
      gets++;
      return read ? await read() : { status };
    },
    generateKnowledgeCard: async () => {
      generations++;
      return generate ? await generate() : { status: "pending" };
    },
  };
  const dependencies = {
    zustand: { create },
    "@/services/knowledgeCard": api,
    "@/stores/toast": { useToastStore: { getState: () => ({ showToast() {} }) } },
  };
  const exports = {};
  script.runInNewContext({
    exports,
    require: (name) => {
      assert.ok(dependencies[name], name);
      return dependencies[name];
    },
    Error,
    Date,
    Map,
    window: {
      setInterval: (fn) => {
        const id = ++nextTimer;
        timers.set(id, fn);
        return id;
      },
      clearInterval: (id) => timers.delete(id),
    },
  });
  return {
    store: () => exports.useKnowledgeCardStore.getState(),
    counts: () => ({ gets, generations, timers: timers.size }),
  };
}
test("new exercise only reads a missing card; it does not start generation", async () => {
  const f = fixture();
  await f.store().prefetch("kp");
  await f.store().prefetch("kp");
  assert.deepEqual(f.counts(), { gets: 1, generations: 0, timers: 0 });
  assert.equal(f.store().byKp.kp.bundle.status, "not_generated");
});
test("opening during the initial read waits for it; repeated opens generate only once", async () => {
  const pending = deferred(),
    f = fixture({ read: () => pending.promise });
  const read = f.store().prefetch("kp");
  const first = f.store().openCard("kp"),
    second = f.store().openCard("kp");
  assert.equal(f.counts().generations, 0);
  pending.resolve({ status: "not_generated" });
  await Promise.all([read, first, second]);
  assert.deepEqual(f.counts(), { gets: 1, generations: 1, timers: 1 });
});
test("an existing card opens repeatedly without generating again", async () => {
  const f = fixture({ status: "ready" });
  await f.store().openCard("kp");
  await f.store().openCard("kp");
  assert.deepEqual(f.counts(), { gets: 1, generations: 0, timers: 0 });
});
test("an already accepted generation is observed without submitting another one", async () => {
  const f = fixture({ status: "generating" });
  await f.store().prefetch("kp");
  await f.store().openCard("kp");
  assert.deepEqual(f.counts(), { gets: 1, generations: 0, timers: 1 });
});
test("a failed card remains available for explicit retry, without automatically generating again", async () => {
  const f = fixture({ status: "failed" });
  await f.store().openCard("kp");
  assert.equal(f.counts().generations, 0);
  await f.store().retryGenerate("kp");
  assert.equal(f.counts().generations, 1);
});
test("provider failure is shown without another generation on prefetch", async () => {
  const f = fixture({
    generate: async () => {
      throw Error("模型服务暂时不可用");
    },
  });
  await f.store().openCard("kp");
  await f.store().prefetch("kp");
  assert.deepEqual(f.counts(), { gets: 1, generations: 1, timers: 0 });
  assert.equal(f.store().byKp.kp.error, "模型服务暂时不可用");
  assert.equal(f.store().byKp.kp.loading, false);
});
