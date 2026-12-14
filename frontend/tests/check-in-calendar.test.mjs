import assert from "node:assert/strict";
import { test } from "node:test";
import { compileTestModule } from "./helpers/vm-module.mjs";

function harness() {
  const storage = new Map();
  let generation = 0;
  let now = new Date("2027-01-07T04:00:00Z");
  let calls = 0;
  let response = {
    today: "2027-01-07",
    timezone: "Asia/Shanghai",
    checked_dates: [],
    current_streak: 0,
  };
  let fetcher = async () => structuredClone(response);
  const module = { exports: {} };
  class Clock extends Date {
    constructor(...args) {
      super(...(args.length ? args : [now]));
    }
  }
  compileTestModule(new URL("../src/utils/checkInCalendar.ts", import.meta.url), {
    target: "ES5",
  }).runInNewContext({
    module,
    exports: module.exports,
    Date: Clock,
    Intl,
    require(name) {
      if (name.includes("services/stats"))
        return {
          getCheckInCalendar: () => {
            calls++;
            return fetcher();
          },
        };
      return {
        getCacheGeneration: () => generation,
        readCache: (namespace, scope) => storage.get(`${namespace}:${scope}`) ?? null,
        writeCache: (namespace, scope, version, data) => storage.set(`${namespace}:${scope}`, data),
      };
    },
  });
  return {
    ...module.exports,
    storage,
    get calls() {
      return calls;
    },
    setResponse: (data) => {
      response = data;
    },
    setFetcher: (value) => {
      fetcher = value;
    },
    setNow: (value) => {
      now = new Date(value);
    },
    clear: () => {
      generation++;
      storage.clear();
    },
  };
}
const data = (checked = true) => ({
  today: "2027-01-07",
  timezone: "Asia/Shanghai",
  checked_dates: checked ? ["2027-01-07"] : [],
  current_streak: checked ? 1 : 0,
});

test("completed check-in is reused throughout the same server day and separated by account", async () => {
  const h = harness();
  h.setResponse(data());
  await h.loadCheckInCalendar("alice");
  await h.loadCheckInCalendar("alice");
  assert.equal(h.calls, 1);
  assert.equal(h.readCheckInCache("bob"), null);
  await h.loadCheckInCalendar("bob");
  assert.equal(h.calls, 2);
  h.setNow("2027-01-07T15:59:59Z");
  assert.ok(h.readCheckInCache("alice"));
  h.setNow("2027-01-07T16:00:00Z");
  assert.equal(h.readCheckInCache("alice"), null);
  h.setResponse({ ...data(false), today: "2027-01-08" });
  await h.loadCheckInCalendar("alice");
  assert.equal(h.calls, 3);
});

test("unchecked cache refreshes on reopen and then becomes stable after check-in", async () => {
  const h = harness();
  h.setResponse(data(false));
  await h.loadCheckInCalendar("alice");
  assert.ok(h.readCheckInCache("alice"));
  h.setResponse(data());
  await h.loadCheckInCalendar("alice");
  assert.equal(h.calls, 2);
  await h.loadCheckInCalendar("alice");
  assert.equal(h.calls, 2);
});

test("concurrent openings share a request and logout prevents stale writes", async () => {
  const h = harness();
  let resolve;
  h.setFetcher(
    () =>
      new Promise((done) => {
        resolve = done;
      }),
  );
  const first = h.loadCheckInCalendar("alice");
  const second = h.loadCheckInCalendar("alice");
  assert.equal(h.calls, 1);
  h.clear();
  resolve(data());
  const results = await Promise.allSettled([first, second]);
  assert.ok(results.every((result) => result.status === "rejected"));
  assert.equal(h.readCheckInCache("alice"), null);
  h.setFetcher(async () => data());
  await h.loadCheckInCalendar("alice");
  assert.equal(h.calls, 2);
});

test("offline refresh keeps unchecked cached records and can be retried", async () => {
  const h = harness();
  h.setResponse(data(false));
  await h.loadCheckInCalendar("alice");
  h.setFetcher(async () => {
    throw Error("offline");
  });
  await assert.rejects(h.loadCheckInCalendar("alice"));
  assert.ok(h.readCheckInCache("alice"));
  h.setFetcher(async () => data());
  await h.loadCheckInCalendar("alice");
  assert.equal(h.calls, 3);
});

test("month grids align Monday-first across year boundaries and leap days", () => {
  const h = harness();
  const november = h.checkInMonth("2026-11-07", 0);
  assert.equal(november.cells.length, 42);
  assert.equal(november.cells[6].date, "2026-11-01");
  assert.equal(november.cells[35].date, "2026-11-30");
  const prior = h.checkInMonth("2027-01-07", -2);
  assert.equal(prior.label, "2026年11月");
  const leap = h.checkInMonth("2024-03-01", -1);
  assert.equal(leap.cells.filter(Boolean).length, 29);
  assert.equal(leap.cells.find((cell) => cell?.day === 29).date, "2024-02-29");
});
