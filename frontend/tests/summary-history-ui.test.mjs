import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { act, mockApi, render, screen, userEvent, waitFor, within } from "./helpers/browser.mjs";

const { default: SessionSummaryPage } = await import("../src/pages/SessionSummaryPage.tsx");
const { default: History } = await import("../src/pages/History.tsx");
const { default: HistoryDetail } = await import("../src/pages/HistoryDetail.tsx");
const { useToastStore } = await import("../src/stores/toast.ts");
const { dispatchBackInterceptors } = await import("../src/utils/backIntercept.ts");

const id = "learning-1";
const summaryRoot = `/api/v1/sessions/${id}/summary`;
const summary = {
  outline_id: "photography",
  unanswered_count: 1,
  total_answered: 2,
  correct_count: 1,
  correct_rate: 50,
  session_type: "normal",
  review_pool_remaining: null,
  summary_status: "ready",
  summary_content: JSON.stringify({
    overall: "已经理解基础概念。",
    highlight: "能识别光圈。",
    suggestion: "继续复习适用条件。",
  }),
  question_details: [
    { kp_title: "光圈", answer_duration_seconds: 100, learning_result: { eligible_retest: true } },
    { kp_title: "光圈", answer_duration_seconds: null, learning_result: null },
  ],
};
const item = {
  response_id: "response-1",
  question_id: "question-1",
  kp_id: "aperture",
  kp_title: "光圈",
  outline_id: "photography",
  outline_domain: "摄影",
  question_type: "choice_single",
  question_content: {
    stem: "怎样增加景深？",
    options: [
      { label: "A", text: "收小光圈" },
      { label: "B", text: "放大光圈" },
    ],
  },
  user_answer: "A",
  standard_answer: "A",
  final_verdict: "ai_correct",
  ai_grading: { correct: true, explanation: "其他条件相同，收小光圈能增加景深。" },
  answered_at: "2026-11-01T12:00:00Z",
  is_give_up: false,
  is_bookmarked: false,
  learning_result: { stage_label: "已验证" },
  dispute_messages: [],
};

function renderPages(entry = `/learn/summary/${id}`) {
  const ui = render(
    h(
      MemoryRouter,
      { initialEntries: [entry] },
      h(
        Routes,
        null,
        h(Route, { path: "/learn/summary/:sessionId", element: h(SessionSummaryPage) }),
        h(Route, { path: "/history", element: h(History) }),
        h(Route, { path: "/history/:id", element: h(HistoryDetail) }),
        h(Route, { path: "/mastery", element: h("h1", null, "掌握页面") }),
      ),
    ),
  );
  return { ...ui, user: userEvent.setup() };
}

function historyPage(items, total = items.length) {
  return { items, total, offset: 0, limit: 20 };
}

afterEach(() => useToastStore.setState(useToastStore.getInitialState()));

test("summary counts unknown time separately, scopes history to its session and bookmarks from detail", async () => {
  let bookmarkCalls = 0;
  mockApi({
    [`GET ${summaryRoot}/detail`]: summary,
    "GET /api/v1/history": (_request, url) => {
      assert.equal(url.searchParams.get("session_id"), id);
      assert.equal(url.searchParams.get("date_from"), null);
      return historyPage([item]);
    },
    "GET /api/v1/history/response-1": item,
    "POST /api/v1/history/question-1/bookmark": () => {
      bookmarkCalls++;
      return { is_bookmarked: true };
    },
  });
  const { user } = renderPages();
  assert.ok(await screen.findByRole("heading", { name: "已经理解基础概念。" }));
  assert.equal(screen.getByText("平均用时").parentElement.firstChild.textContent, "1分40秒");
  assert.ok(screen.getByText("本次学习 · 1 个知识点"));
  assert.ok(screen.getByText(/1 题未答，未计入正确率/));
  await user.click(screen.getByRole("button", { name: "独立复测说明" }));
  const help = within(screen.getByRole("dialog", { name: "独立复测" }));
  assert.ok(help.getByText(/同一天反复练习/));
  await user.click(help.getByRole("button", { name: "关闭" }));
  await user.click(screen.getByRole("button", { name: "答题历史" }));
  assert.ok(screen.getByText("仅显示本次小结的答题记录"));
  await user.click(await screen.findByRole("button", { name: /怎样增加景深/ }));
  assert.ok(await screen.findByText(item.ai_grading.explanation));
  assert.ok(screen.getByText("已验证"));
  await user.click(screen.getByTitle("收藏"));
  assert.ok(await screen.findByTitle("取消收藏"));
  assert.equal(bookmarkCalls, 1);
});

test("failed AI evaluation can retry, then the ready content is restored from the session cache", async () => {
  let details = 0;
  let regenerations = 0;
  let polls = 0;
  mockApi({
    [`GET ${summaryRoot}/detail`]: () => {
      details++;
      return { ...summary, summary_status: "failed", summary_content: null };
    },
    [`POST ${summaryRoot}/generate`]: () => {
      regenerations++;
      return { status: "started" };
    },
    [`GET ${summaryRoot}/status`]: () => {
      polls++;
      return { status: "ready", content: "**复习时先回想概念。**" };
    },
  });
  const view = renderPages();
  assert.ok(await screen.findByText("学习评价暂不可用"));
  assert.ok(screen.getByText("本次学习已完成"));
  await view.user.click(screen.getByRole("button", { name: "重试" }));
  assert.ok(await screen.findByText("复习时先回想概念。"));
  view.unmount();
  renderPages();
  assert.ok(screen.getByText("复习时先回想概念。"));
  assert.equal(details, 1);
  assert.equal(regenerations, 1);
  assert.equal(polls, 1);
});

test("review summary refreshes its debt after a stale continuation and returns to mastery", async () => {
  let details = 0;
  let continueCalls = 0;
  mockApi({
    [`GET ${summaryRoot}/detail`]: () => ({
      ...summary,
      session_type: "review",
      review_pool_remaining: ++details === 1 ? 3 : 0,
    }),
    "POST /api/v1/sessions/review": async (request) => {
      continueCalls++;
      assert.deepEqual(await request.json(), { kp_id: null, outline_id: null });
      return Response.json({ detail: "没有剩余题目" }, { status: 409 });
    },
  });
  const { user } = renderPages();
  const next = await screen.findByRole("button", { name: "继续复习（3 个）" });
  assert.ok(screen.queryByRole("button", { name: "预约巩固课堂" }) === null);
  await user.dblClick(next);
  await waitFor(() => assert.ok(screen.queryByRole("button", { name: /继续复习/ }) === null));
  assert.equal(continueCalls, 1);
  assert.equal(useToastStore.getState().message, "都已经复习完了");
  await act(async () => assert.equal(dispatchBackInterceptors(), true));
  assert.ok(screen.getByRole("heading", { name: "掌握页面" }));
});

test("history pagination de-duplicates results and resets offset when the verdict changes", async (t) => {
  let nearEnd;
  const original = globalThis.IntersectionObserver;
  globalThis.IntersectionObserver = class {
    constructor(callback) {
      nearEnd = callback;
    }
    observe() {}
    disconnect() {}
  };
  t.after(() => {
    globalThis.IntersectionObserver = original;
  });
  const firstPage = Array.from({ length: 20 }, (_, i) => ({
    ...item,
    response_id: `answer-${i}`,
    question_id: `q-${i}`,
    question_content: { ...item.question_content, stem: `考点练习 ${i + 1}` },
  }));
  const extra = { ...item, response_id: "last-answer" };
  const requests = [];
  mockApi({
    "GET /api/v1/history": (_request, url) => {
      const offset = Number(url.searchParams.get("offset"));
      const verdict = url.searchParams.get("verdict");
      requests.push([offset, verdict]);
      if (verdict === "ai_incorrect") return historyPage([]);
      return historyPage(offset ? [firstPage.at(-1), extra] : firstPage, 21);
    },
  });
  const { user } = renderPages(`/history?session_id=${id}`);
  assert.ok(await screen.findByText("共 21 条记录"));
  await waitFor(() => assert.ok(nearEnd));
  await act(async () => {
    nearEnd([{ isIntersecting: true }]);
    nearEnd([{ isIntersecting: true }]);
  });
  assert.ok(await screen.findByText(item.question_content.stem));
  assert.equal(screen.getAllByText("考点练习 20").length, 1);
  await user.click(screen.getByRole("button", { name: "错误", exact: true }));
  assert.ok(await screen.findByText("没有找到相关题目"));
  assert.deepEqual(requests, [
    [0, null],
    [20, null],
    [0, "ai_incorrect"],
  ]);
});
