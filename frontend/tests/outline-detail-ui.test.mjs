import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter, Route, Routes, Link } from "react-router-dom";
import { act, mockApi, render, screen, userEvent, waitFor, within } from "./helpers/browser.mjs";

const { default: OutlineDetail } = await import("../src/pages/OutlineDetail.tsx");
const { useAuthStore } = await import("../src/stores/auth.ts");
const { useToastStore } = await import("../src/stores/toast.ts");
const { dispatchBackInterceptors } = await import("../src/utils/backIntercept.ts");

const endpoint = "GET /api/v1/outlines/photography/learning-summaries";
const items = Array.from({ length: 22 }, (_, i) => ({
  kp_id: `point-${i + 1}`,
  title: i === 0 ? "光圈" : `专题 ${i + 1}`,
  chapter_index: i % 9,
  chapter_title: `摄影章节 ${(i % 9) + 1}`,
  summary: i % 2 === 0 ? "掌握趋势：理解基础概念\n薄弱点与误区：\n需要持续复习" : null,
  status: i % 2 === 0 ? "ready" : i === 1 ? "processing" : "empty",
  updating: i === 1,
  record_updated_at: i % 2 === 0 ? "2026-11-01T10:00:00Z" : null,
}));
const summary = { outline_id: "photography", domain: "摄影入门", items };

function renderOutline() {
  render(
    h(
      MemoryRouter,
      { initialEntries: ["/outlines/photography"] },
      h(Link, { to: "/outlines/another" }, "切换到另一个目标"),
      h(
        Routes,
        null,
        h(Route, { path: "/outlines/:id", element: h(OutlineDetail) }),
        h(Route, { path: "/outlines/photography/materials", element: h("h1", null, "摄影资料页") }),
      ),
    ),
  );
  return userEvent.setup();
}

afterEach(() => {
  useAuthStore.setState(useAuthStore.getInitialState());
  useToastStore.setState(useToastStore.getInitialState());
});

test("knowledge summaries paginate, filter by chapter and state, and render the expanded record", async () => {
  mockApi({ [endpoint]: summary });
  const user = renderOutline();
  assert.ok(await screen.findByRole("heading", { level: 1, name: "摄影入门" }));
  assert.ok(screen.queryByRole("heading", { name: "专题 22" }) === null);
  await user.click(screen.getByRole("button", { name: /继续查看/ }));
  assert.ok(screen.getByRole("heading", { name: "专题 22" }));
  assert.ok(screen.getByText("已显示全部 22 个知识点"));
  await user.click(screen.getByRole("button", { name: /已有小结/ }));
  assert.ok(screen.queryByRole("heading", { name: "专题 2" }) === null);
  await user.click(screen.getByRole("button", { name: "全部章节" }));
  const selector = within(screen.getByRole("dialog", { name: "选择章节" }));
  const search = selector.getByRole("textbox", { name: "搜索章节" });
  await user.type(search, "没有此章");
  assert.ok(selector.getByText("没有找到相关章节"));
  await user.clear(search);
  await user.type(search, "章节 1");
  await user.click(selector.getByRole("button", { name: /摄影章节 1/ }));
  assert.ok(screen.queryByRole("heading", { name: "专题 3" }) === null);
  const point = screen.getByRole("heading", { name: "光圈" });
  const detail = point.closest("details");
  await user.click(point.closest("summary"));
  await waitFor(() => assert.equal(detail.open, true));
  const body = within(detail);
  assert.ok(body.getByRole("heading", { name: "掌握情况" }));
  assert.ok(body.getByText("理解基础概念"));
  assert.ok(body.getByText("暂无相关记录"));
  await user.click(body.getByRole("button", { name: "收起" }));
  await waitFor(() => assert.equal(detail.open, false));
  await user.type(screen.getByRole("textbox", { name: "搜索知识点" }), "其他问题");
  assert.ok(screen.getByRole("heading", { name: "没有找到相关知识点" }));
  await user.click(screen.getByRole("button", { name: "清除筛选" }));
  assert.ok(screen.getByRole("heading", { name: "专题 2" }));
});

test("a failed goal request recovers and help returns focus without changing the goal", async () => {
  let attempts = 0;
  mockApi({
    [endpoint]: () =>
      ++attempts === 1
        ? Response.json({ detail: "Unavailable" }, { status: 503 })
        : { ...summary, items: [{ ...items[1], status: "failed", updating: false }] },
  });
  const user = renderOutline();
  assert.ok(await screen.findByRole("alert"));
  await user.click(screen.getByRole("button", { name: "重新加载" }));
  assert.ok(await screen.findByText("你的学习，会在这里留下记录"));
  assert.ok(screen.getByText("本次整理尚未完成，后续有新学习记录时会再次尝试。"));
  const help = screen.getByRole("button", { name: "学习小结说明" });
  await user.click(help);
  const dialog = screen.getByRole("dialog", { name: "关于学习小结" });
  assert.ok(document.activeElement === dialog, "focus moved to the expected control");
  await user.keyboard("{Shift>}{Tab}{/Shift}");
  assert.ok(
    document.activeElement === within(dialog).getByRole("button", { name: "关闭" }),
    "focus moved to the expected control",
  );
  await act(async () => assert.equal(dispatchBackInterceptors(), true));
  assert.ok(screen.queryByRole("dialog") === null);
  assert.ok(document.activeElement === help, "focus moved to the expected control");
  assert.ok(screen.getByRole("heading", { level: 1, name: "摄影入门" }));
});

test("switching goals ignores the old pending response and preserves the new empty list", async () => {
  let resolveOld;
  const first = new Promise((resolve) => {
    resolveOld = resolve;
  });
  let requested = false;
  mockApi({
    [endpoint]: async () => {
      requested = true;
      await first;
      return summary;
    },
    "GET /api/v1/outlines/another/learning-summaries": {
      outline_id: "another",
      domain: "新目标",
      items: [],
    },
  });
  const user = renderOutline();
  await waitFor(() => assert.equal(requested, true));
  await user.click(screen.getByRole("link", { name: "切换到另一个目标" }));
  assert.ok(await screen.findByRole("heading", { name: "暂无知识点" }));
  await act(async () => resolveOld());
  assert.ok(screen.getByRole("heading", { level: 1, name: "新目标" }));
  assert.ok(screen.queryByRole("heading", { name: "摄影入门" }) === null);
});

test("ordinary accounts open the goal's material tab", async () => {
  const profile = {
    id: "learner",
    username: "learner",
    nickname: "学习者",
    level: 1,
  };
  useAuthStore.getState().login("learner", "refresh", profile);
  mockApi({ [endpoint]: { ...summary, items: [] } });
  const user = renderOutline();
  const materials = screen.getByRole("button", { name: "资料", exact: true });
  await user.click(materials);
  assert.ok(screen.getByRole("heading", { name: "摄影资料页" }));
});
