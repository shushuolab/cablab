import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter, Route, Routes, useSearchParams } from "react-router-dom";
import { mockApi, render, screen, userEvent, waitFor, within } from "./helpers/browser.mjs";

const { default: Mastery } = await import("../src/pages/Mastery.tsx");
const { useToastStore } = await import("../src/stores/toast.ts");
afterEach(() => useToastStore.setState(useToastStore.getInitialState()));

globalThis.ResizeObserver = class {
  observe() {}
  disconnect() {}
};

const endpoint = "GET /api/v1/stats/mastery";
const forecast = { kind: "improve", source: "supplement", questions: 2, strength: 78 };
const goal = {
  outline_id: "photography",
  title: "摄影入门",
  status: "active",
  plan_id: "active-plan",
  total_kps: 7,
  practiced_kps: 7,
  strength: 54.1,
  assessment_available: true,
  review_count: 2,
  review_questions: 3,
  next_review_at: null,
  review_session_id: null,
  forecast,
  daily_remaining: 0,
  daily_status: "completed",
};
const point = {
  id: "aperture",
  title: "光圈",
  domain: goal.title,
  outline_id: goal.outline_id,
  stage: "relearning",
  stage_label: "重新学习",
  needs_verification: true,
  stability_days: 2,
  evidence_days: 1,
  assessment_available: true,
  curve_preliminary: true,
  next_review_at: null,
  strength: 32,
  state: "fading",
  days_overdue: 2,
  forecast,
  recent_attempts: [
    { at: "2026-11-01T10:00:00Z", correct: false, kind: "reference", target_id: "conditions" },
    { at: "2026-11-02T10:00:00Z", correct: true, kind: "assisted", target_id: "conditions" },
  ],
  target_details: [{ id: "conditions", title: "适用条件", verified: false, strength: 25 }],
  curve: [
    { days: 0, value: 32 },
    { days: 4, value: 20 },
  ],
};
const points = [
  point,
  ...Array.from({ length: 6 }, (_, i) => ({
    ...point,
    id: `kp-${i + 2}`,
    title: `知识点 ${i + 2}`,
    state: "solid",
    needs_verification: false,
  })),
];

function dashboard(overrides) {
  return {
    goals: [goal],
    kps: points,
    overview: { updated_at: new Date().toISOString() },
    retention: { points: [], current: null, delta_month_pp: null },
    milestones: [],
    ...overrides,
  };
}

function LearningDestination() {
  const [params] = useSearchParams();
  return h(
    "h1",
    null,
    params.has("plan_id")
      ? `今日计划 ${params.get("plan_id")} · ${params.get("auto_start")}`
      : `复习会话 ${params.get("session_id")}`,
  );
}

function renderMastery() {
  render(
    h(
      MemoryRouter,
      { initialEntries: ["/mastery"] },
      h(
        Routes,
        null,
        h(Route, { path: "/mastery", element: h(Mastery) }),
        h(Route, { path: "/learn", element: h(LearningDestination) }),
      ),
    ),
  );
  return userEvent.setup();
}

test("daily learning takes precedence over a saved review session", async () => {
  mockApi({
    [endpoint]: dashboard({
      goals: [
        { ...goal, daily_remaining: 4, daily_status: "in_progress", review_session_id: "older" },
      ],
    }),
  });
  const user = renderMastery();
  await user.click(await screen.findByRole("button", { name: "继续今日学习" }));
  assert.ok(screen.getByRole("heading", { name: "今日计划 active-plan · 1" }));
});

test("knowledge point filtering and details lead to one targeted practice retry", async () => {
  let reviews = 0;
  mockApi({
    [endpoint]: dashboard(),
    "POST /api/v1/sessions/review": async (request) => {
      ++reviews;
      assert.deepEqual(await request.json(), { kp_id: "aperture", outline_id: null });
      return reviews === 1
        ? Response.json({ detail: "复习队列正在更新" }, { status: 409 })
        : { id: "targeted-review" };
    },
  });
  const user = renderMastery();
  await user.click(await screen.findByRole("button", { name: /摄影入门/ }));
  assert.ok(screen.queryByRole("button", { name: /^知识点 7/ }) === null);
  await user.click(screen.getByRole("button", { name: /查看更多/ }));
  assert.ok(screen.getByRole("button", { name: /^知识点 7/ }));
  await user.click(screen.getByRole("button", { name: "待验证" }));
  assert.ok(screen.queryByRole("button", { name: /^知识点 7/ }) === null);
  await user.click(screen.getByRole("button", { name: /光圈/ }));
  const detail = within(screen.getByRole("dialog", { name: "光圈" }));
  assert.ok(detail.getByRole("heading", { name: "最近练习" }));
  assert.ok(detail.getByRole("img", { name: "未来两周的记忆预测曲线" }));
  assert.ok(detail.getByRole("listitem", { name: /答错$/ }));
  assert.ok(detail.getByRole("listitem", { name: /学习练习$/ }));
  const practice = detail.getByRole("button", { name: "针对练习" });
  await user.click(practice);
  await waitFor(() => assert.equal(useToastStore.getState().message, "复习队列正在更新"));
  await user.click(practice);
  assert.ok(await screen.findByRole("heading", { name: "复习会话 targeted-review" }));
  assert.equal(reviews, 2);
});

test("stale forecast is withheld until refreshed and an incomplete review uses its existing session", async () => {
  let calls = 0;
  mockApi({
    [endpoint]: () =>
      dashboard({
        goals: [{ ...goal, review_session_id: "existing-review" }],
        overview: { updated_at: ++calls === 1 ? "2020-01-01T00:00:00Z" : new Date().toISOString() },
        retention: {
          points: [
            { week_label: "第一周", value: 60 },
            { week_label: "第二周", value: 70 },
          ],
          current: 70,
        },
      }),
  });
  const user = renderMastery();
  const stale = await screen.findByText("数据待更新，提升预测暂不可用");
  assert.ok(screen.queryByText(/再独立答对 2 题/) === null);
  await user.click(within(stale.parentElement).getByRole("button", { name: "刷新" }));
  assert.ok(await screen.findByText(/再独立答对 2 题/));
  await user.click(screen.getByRole("button", { name: /记忆保持率/ }));
  assert.ok(screen.getByText("第二周"));
  await user.click(screen.getByRole("button", { name: "继续复习" }));
  assert.ok(screen.getByRole("heading", { name: "复习会话 existing-review" }));
});
