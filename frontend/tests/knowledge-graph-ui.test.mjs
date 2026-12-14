import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { Link, MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { act, mockApi, render, screen, userEvent, within } from "./helpers/browser.mjs";

const { default: KnowledgeGraph } = await import("../src/pages/KnowledgeGraph.tsx");

const chapter = {
  index: 1,
  title: "抽样与估计",
  children: [
    {
      id: "sampling-error",
      title: "抽样误差",
      description: "样本的随机性会影响估计精度。",
      mastery_tag: "mastered",
      stats: { total_answered: 7, correct_rate: 0.857, latest_mastery: 82.6 },
    },
    {
      id: "sampling-strata",
      title: "分层抽样",
      mastery_tag: "partial",
      stats: { total_answered: 1, correct_rate: 1, latest_mastery: null },
    },
    { id: "interval", title: "置信区间", mastery_tag: "unknown", stats: null },
  ],
};
const graph = {
  outline_id: "statistics",
  domain: "统计学",
  status: "active",
  chapters: [chapter, { index: 2, title: "回归入门", children: [] }],
  kp_stats: { total: 3, mastered: 1, partial: 1, unknown: 1 },
};
const noTopics = {
  outline_id: "empty",
  domain: "还没有章节的目标",
  status: "active",
  chapters: [],
  kp_stats: { total: 0, mastered: 0, partial: 0, unknown: 0 },
};
const graphRequest = "GET /api/v1/outlines/statistics/graph";

function History() {
  const location = useLocation();
  return h("output", null, location.pathname + location.search);
}

function renderGraph() {
  return render(
    h(
      MemoryRouter,
      { initialEntries: ["/outlines/statistics/graph"] },
      h(Link, { to: "/outlines/empty/graph" }, "切换目标"),
      h(
        Routes,
        null,
        h(Route, { path: "/outlines/:id/graph", element: h(KnowledgeGraph) }),
        h(Route, { path: "/history", element: h(History) }),
      ),
    ),
  );
}

test("知识图谱展开章节，辨认不同答题状态，并打开指定知识点的历史", async () => {
  mockApi({ [graphRequest]: graph });
  const { container } = renderGraph();
  const user = userEvent.setup();
  assert.ok(await screen.findByRole("heading", { name: "统计学" }));
  assert.equal(container.querySelector(".kg-overview-fill").style.width, "33%");
  assert.ok(screen.getByText("保持稳定 1"));
  assert.ok(screen.getByText("暂无知识点"));

  const chapterToggle = screen.getByRole("button", { name: /抽样与估计/ });
  await user.click(chapterToggle);
  assert.ok(screen.queryByRole("button", { name: "抽样误差" }) === null);
  await user.click(chapterToggle);
  const stable = screen.getByRole("button", { name: "抽样误差" });
  await user.click(stable);
  const detail = within(container.querySelector(".kg-detail-panel"));
  assert.ok(detail.getByText("样本的随机性会影响估计精度。"));
  assert.ok(detail.getByText("保持稳定"));
  assert.ok(detail.getByText("86%"));
  assert.ok(detail.getByText("83"));
  await user.click(stable);
  assert.ok(screen.queryByRole("heading", { name: "抽样误差" }) === null);

  await user.click(screen.getByRole("button", { name: "分层抽样" }));
  const partial = within(container.querySelector(".kg-detail-panel"));
  assert.ok(partial.getByText("学习中"));
  assert.ok(partial.getByText("-"));
  await user.click(partial.getByRole("button", { name: "×" }));
  await user.click(screen.getByRole("button", { name: "置信区间" }));
  const unknown = within(container.querySelector(".kg-detail-panel"));
  assert.ok(unknown.getByText("未验证或需补学"));
  assert.ok(unknown.getByText("暂无答题记录"));
  await user.click(unknown.getByRole("button", { name: "查看历史" }));
  assert.ok(screen.getByText("/history?kp_id=interval"));
});

test("切换目标后忽略旧图谱的迟到结果，空图谱仍显示正确的统计", async () => {
  const oldRequest = Promise.withResolvers();
  const requested = Promise.withResolvers();
  mockApi({
    [graphRequest]: () => {
      requested.resolve();
      return oldRequest.promise;
    },
    "GET /api/v1/outlines/empty/graph": noTopics,
  });
  const { container } = renderGraph();
  const user = userEvent.setup();
  await requested.promise;
  await user.click(screen.getByRole("link", { name: "切换目标" }));
  assert.ok(await screen.findByRole("heading", { name: noTopics.domain }));
  await act(async () => oldRequest.resolve(graph));
  assert.ok(screen.queryByRole("heading", { name: graph.domain }) === null);
  assert.equal(container.querySelector(".kg-overview-fill").style.width, "0%");
  assert.ok(screen.getByText("未验证或需补学 0"));
});

test("图谱服务返回错误时不展示缺少依据的掌握数据", async () => {
  mockApi({
    [graphRequest]: () => Response.json({ detail: "暂无该目标的知识图谱" }, { status: 404 }),
  });
  renderGraph();
  assert.ok(await screen.findByText(/暂无该目标的知识图谱/));
  assert.ok(screen.queryByText(/保持稳定/) === null);
});
