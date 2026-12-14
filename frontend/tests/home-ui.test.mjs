import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { act, mockApi, render, screen, userEvent, waitFor, within } from "./helpers/browser.mjs";

const { default: Home } = await import("../src/pages/Home.tsx");
const { readCurrentGoal } = await import("../src/utils/currentGoal.ts");
const { dispatchBackInterceptors } = await import("../src/utils/backIntercept.ts");
const { useToastStore } = await import("../src/stores/toast.ts");

globalThis.matchMedia = window.matchMedia.bind(window);
class LayoutObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}
globalThis.IntersectionObserver = LayoutObserver;
globalThis.ResizeObserver = LayoutObserver;
window.HTMLElement.prototype.scrollTo = () => {};
window.HTMLElement.prototype.hasPointerCapture = () => false;

const stats = {
  today_completed_count: 4,
  today_target_questions: 10,
  streak: { current: 3 },
  total_answers: 20,
  total_correct_rate: 80,
};
const topics = [
  { id: "math", domain: "概率统计", status: "active" },
  { id: "history", domain: "近代历史", status: "active" },
  { id: "archived", domain: "已归档的旧目标", status: "archived" },
];
const today = { answered: 1, new_count: 1, review_count: 0, correct_rate: 100 };

beforeEach(() => {
  useToastStore.setState(useToastStore.getInitialState(), true);
});

function LocationView() {
  const route = useLocation();
  return h(
    "output",
    null,
    [route.pathname + route.search, route.state?.topic].filter(Boolean).join("｜"),
  );
}

function renderHome() {
  return render(
    h(
      MemoryRouter,
      { initialEntries: ["/"] },
      h(
        Routes,
        null,
        h(Route, { path: "/", element: h(Home) }),
        h(Route, { path: "*", element: h(LocationView) }),
      ),
    ),
  );
}

function homeRoutes() {
  const routes = {
    "GET /api/v1/stats/dashboard": stats,
    "GET /api/v1/outlines": { outlines: topics },
    "GET /api/v1/plans/outline/math": { id: "math-plan" },
    "GET /api/v1/plans/outline/history": { id: "history-plan" },
    "GET /api/v1/plans/math-plan/daily-queue": {
      queue: [{ is_new: true }, { is_new: false }],
      total: 2,
      remaining_minutes: 7,
    },
    "GET /api/v1/plans/history-plan/daily-queue": { queue: [], total: 0, remaining_minutes: 0 },
    "GET /api/v1/stats/plans/math-plan/today": today,
    "GET /api/v1/stats/plans/history-plan/today": {
      ...today,
      today_session_id: "history-finished",
    },
  };
  return routes;
}

test("首次使用直接显示首页，选择示例主题会进入目标创建", async () => {
  mockApi({ "GET /api/v1/stats/dashboard": stats, "GET /api/v1/outlines": { outlines: [] } });
  renderHome();
  const user = userEvent.setup();
  assert.ok(await screen.findByRole("heading", { name: "创建第一个目标" }));
  assert.equal(screen.queryByRole("dialog"), null);
  assert.ok(screen.getByRole("button", { name: "创建学习目标" }));
  await user.click(screen.getByRole("button", { name: /Python 入门/ }));
  assert.ok(await screen.findByText("/outlines/new/guided｜Python 入门"));
});

test("首页按当前目标继续学习，并隐藏已归档目标", async () => {
  mockApi(homeRoutes());
  renderHome();
  const user = userEvent.setup();
  assert.equal(
    (await screen.findByRole("progressbar", { name: "今日总答题进度" })).getAttribute("value"),
    "4",
  );
  assert.ok(screen.queryByText("已归档的旧目标") === null);
  await user.click(screen.getByRole("button", { name: "继续学习" }));
  assert.ok(await screen.findByText("/learn?plan_id=math-plan&auto_start=1"));
});

test("切换到已完成的目标后打开该目标的当日回顾", async () => {
  mockApi(homeRoutes());
  renderHome();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "切换" }));
  const choices = within(await screen.findByRole("dialog", { name: "切换目标" }));
  await user.click(choices.getByRole("button", { name: /近代历史/ }));
  assert.equal(readCurrentGoal("anonymous"), "history");
  await user.click(await screen.findByRole("button", { name: "今日回顾" }));
  assert.ok(await screen.findByText("/learn/summary/history-finished"));
});

test("首页打卡日历恢复加载失败，能翻到上年并复用当天已打卡记录", async (context) => {
  context.mock.timers.enable({ apis: ["Date"], now: new Date("2026-01-10T02:00:00Z") });
  let attempts = 0;
  mockApi({
    ...homeRoutes(),
    "GET /api/v1/stats/check-ins": () => {
      attempts++;
      if (attempts === 1) return Response.json({ detail: "稍后再试" }, { status: 503 });
      return {
        timezone: "Asia/Shanghai",
        today: "2026-01-10",
        current_streak: 3,
        checked_dates: ["2025-12-29", "2026-01-09", "2026-01-10"],
      };
    },
  });
  renderHome();
  const user = userEvent.setup();
  const entry = await screen.findByRole("button", { name: /查看打卡日历/ });
  await user.click(entry);
  let dialog = within(screen.getByRole("dialog", { name: "打卡日历" }));
  assert.ok(await dialog.findByText("打卡记录加载失败"));
  await user.click(dialog.getByRole("button", { name: "重试" }));
  assert.ok(await dialog.findByRole("heading", { name: "2026年1月" }));
  assert.equal(
    dialog.getByRole("listitem", { name: "2026-01-10，今天，已打卡" }).getAttribute("aria-current"),
    "date",
  );
  assert.ok(dialog.getByRole("listitem", { name: "2026-01-11，未到日期" }));
  assert.equal(dialog.getByRole("button", { name: "下个月" }).disabled, true);
  await user.click(dialog.getByRole("button", { name: "上个月" }));
  assert.ok(dialog.getByRole("heading", { name: "2025年12月" }));
  assert.ok(dialog.getByRole("listitem", { name: "2025-12-29，已打卡" }));
  await user.click(dialog.getByRole("button", { name: "上个月" }));
  assert.ok(dialog.getByRole("heading", { name: "2025年11月" }));
  assert.equal(dialog.getByRole("button", { name: "上个月" }).disabled, true);
  await user.click(dialog.getByRole("button", { name: "关闭" }));
  assert.equal(entry.getAttribute("aria-expanded"), "false");
  await user.click(entry);
  dialog = within(screen.getByRole("dialog", { name: "打卡日历" }));
  assert.ok(dialog.getByRole("listitem", { name: "2026-01-10，今天，已打卡" }));
  assert.equal(attempts, 2);
});

test("首页目标设置保存学习模式，可在保存失败后重试并读取最新配置", async () => {
  let mode = "question_first";
  let attempts = 0;
  mockApi({
    ...homeRoutes(),
    "GET /api/v1/outlines": () => ({
      outlines: [{ ...topics[0], learning_mode: mode }, ...topics.slice(1)],
    }),
    "PUT /api/v1/outlines/math": async (request) => {
      attempts++;
      assert.deepEqual(await request.json(), { learning_mode: "knowledge_first" });
      if (attempts === 1) return Response.json({ detail: "暂时无法保存" }, { status: 409 });
      mode = "knowledge_first";
      return { ...topics[0], learning_mode: mode };
    },
  });
  renderHome();
  const user = userEvent.setup();
  const configure = await screen.findByRole("button", { name: "配置概率统计" });
  await user.click(configure);
  let settings = within(screen.getByRole("dialog", { name: "概率统计" }));
  assert.equal(settings.getByRole("button", { name: "保存" }).disabled, true);
  await user.click(settings.getByRole("button", { name: /先学后练/ }));
  await user.click(settings.getByRole("button", { name: "保存" }));
  await waitFor(() => assert.match(useToastStore.getState().message, /暂时无法保存/));
  assert.equal(
    settings.getByRole("button", { name: /先学后练/ }).getAttribute("aria-pressed"),
    "true",
  );
  const saved = await settings.findByRole("button", { name: "保存" });
  await user.click(saved);
  await waitFor(() => assert.ok(screen.queryByRole("dialog", { name: "概率统计" }) === null));
  await user.click(configure);
  settings = within(screen.getByRole("dialog", { name: "概率统计" }));
  assert.equal(
    settings.getByRole("button", { name: /先学后练/ }).getAttribute("aria-pressed"),
    "true",
  );
  assert.equal(settings.getByRole("button", { name: "保存" }).disabled, true);
  assert.equal(attempts, 2);
});

test("首页删除目标先可返回取消，确认后仅移除选中的目标", async () => {
  let attempts = 0;
  let deleted = false;
  mockApi({
    ...homeRoutes(),
    "GET /api/v1/outlines": () => ({ outlines: deleted ? topics.slice(1) : topics }),
    "DELETE /api/v1/outlines/math": () => {
      if (++attempts === 1) return Response.json({ detail: "暂时无法删除" }, { status: 409 });
      deleted = true;
      return new Response(null, { status: 204 });
    },
  });
  renderHome();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "配置概率统计" }));
  const settings = within(screen.getByRole("dialog", { name: "概率统计" }));
  await user.click(settings.getByRole("button", { name: "删除目标" }));
  let confirmation = within(screen.getByRole("alertdialog", { name: "删除知识目标" }));
  assert.ok(confirmation.getByText(/答题历史、已完成的课堂和辩论记录会保留/));
  act(() => assert.equal(dispatchBackInterceptors(), true));
  assert.ok(screen.queryByRole("alertdialog") === null);
  assert.equal(attempts, 0);

  await user.click(settings.getByRole("button", { name: "删除目标" }));
  confirmation = within(screen.getByRole("alertdialog", { name: "删除知识目标" }));
  await user.click(confirmation.getByRole("button", { name: "删除" }));
  await waitFor(() => assert.match(useToastStore.getState().message, /暂时无法删除/));
  await user.click(await confirmation.findByRole("button", { name: "删除" }));
  await waitFor(() => assert.ok(screen.queryByRole("button", { name: "配置概率统计" }) === null));
  assert.ok(screen.getByRole("button", { name: "配置近代历史" }));
  assert.ok(screen.queryByRole("alertdialog") === null);
  assert.equal(attempts, 2);
});

test("首页目标首次加载失败时，重试后恢复计划并能继续打开今日学习", async () => {
  let attempts = 0;
  mockApi({
    ...homeRoutes(),
    "GET /api/v1/outlines": () => {
      if (++attempts === 1) return Response.json({ detail: "网络故障" }, { status: 503 });
      return { outlines: topics };
    },
  });
  renderHome();
  const user = userEvent.setup();
  assert.ok(await screen.findByText("暂时无法加载"));
  await user.click(screen.getByRole("button", { name: "重新加载" }));
  await user.click(await screen.findByRole("button", { name: "继续学习" }));
  assert.ok(await screen.findByText("/learn?plan_id=math-plan&auto_start=1"));
  assert.equal(attempts, 2);
});
