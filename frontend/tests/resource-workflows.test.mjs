import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter } from "react-router-dom";
import { act, mockApi, render, screen, userEvent, waitFor } from "./helpers/browser.mjs";

const { default: Resources } = await import("../src/pages/Resources.tsx");
const { openResource } = await import("../src/services/resources.ts");
const { useToastStore } = await import("../src/stores/toast.ts");

const first = {
  id: "one",
  source: "web",
  title: "最新学习资料",
  publisher: "示例出版社",
  site_name: "学习站",
  url: "https://learn.invalid/first?chapter=2#proof",
  content_at: "2026-11-25T10:00:00Z",
  cover_available: false,
  cover_version: null,
};
const second = {
  ...first,
  id: "two",
  source: "zhihu",
  title: "旧文章",
  publisher: "",
  site_name: "",
  url: "https://www.zhihu.com/question/example",
  content_at: "2026-11-23T10:00:00Z",
};
const third = {
  ...first,
  id: "three",
  title: "更早的文章",
  content_at: "2026-11-20T10:00:00Z",
  url: "https://learn.invalid/previous",
};
const page = (items, next_cursor = null, flags = {}) => ({
  items,
  next_cursor,
  has_goals: true,
  collecting: false,
  ...flags,
});

const observations = new Map();
class IntersectionObserverFixture {
  constructor(callback) {
    this.callback = callback;
  }
  observe(node) {
    this.node = node;
    observations.set(node, this.callback);
  }
  disconnect() {
    observations.delete(this.node);
  }
}
globalThis.IntersectionObserver = IntersectionObserverFixture;

beforeEach(() => {
  observations.clear();
  useToastStore.setState(useToastStore.getInitialState(), true);
});

function renderResources() {
  return render(h(MemoryRouter, null, h(Resources)));
}

async function enterViewport(selector) {
  const pair = await waitFor(() => {
    const entry = [...observations].find(([node]) => node.matches(selector));
    assert.ok(entry, `observer must be attached to ${selector}`);
    return entry;
  });
  await act(async () => pair[1]([{ target: pair[0], isIntersecting: true }]));
}

test("发现页首页网络失败后可重试，成功保留原文链接的查询和锚点", async (context) => {
  let requests = 0;
  const opened = context.mock.method(window, "open", () => null);
  mockApi({
    "GET /api/v1/resources": () => {
      requests += 1;
      return requests === 1
        ? Response.json({ detail: "服务暂不可用" }, { status: 503 })
        : page([first]);
    },
  });
  renderResources();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "重新加载" }));
  await user.click(await screen.findByRole("button", { name: /最新学习资料.*查看原文/ }));
  assert.equal(opened.mock.callCount(), 1);
  assert.deepEqual(opened.mock.calls[0].arguments, [first.url, "_blank", "noopener,noreferrer"]);
  assert.equal(requests, 2);
});

test("滚动分页拒绝停滞的游标，重试后去重并按内容日期排序", async () => {
  const requests = [];
  mockApi({
    "GET /api/v1/resources": (_, url) => {
      const cursor = url.searchParams.get("cursor");
      requests.push(cursor);
      if (!cursor) return page([first, second], "page-2");
      if (requests.length === 2) return page([second], "page-2");
      if (cursor === "page-2") return page([second], "page-3");
      return page([third]);
    },
  });
  renderResources();
  const user = userEvent.setup();
  await screen.findByText("旧文章");
  await enterViewport(".resource-footer");
  const retry = await screen.findByRole("button", { name: /轻触重试/ });
  assert.equal(
    [...observations].some(([node]) => node.matches(".resource-footer")),
    false,
  );
  await user.click(retry);
  await screen.findByText("已经到底了");
  assert.deepEqual(
    screen.getAllByRole("heading", { level: 2 }).map((item) => item.textContent),
    ["最新学习资料", "旧文章", "更早的文章"],
  );
  assert.deepEqual(requests, [null, "page-2", "page-2", "page-3"]);
});

test("外站小图延迟请求，离开页面时释放地址", async (context) => {
  const create = context.mock.method(URL, "createObjectURL", () => "blob:test-icon");
  const revoke = context.mock.method(URL, "revokeObjectURL", () => undefined);
  let fetched = false;
  mockApi({
    "GET /api/v1/resources": page([{ ...first, icon_available: true, cover_version: "v1" }]),
    "GET /api/v1/resources/one/cover": () => {
      fetched = true;
      return new Response("example image", { headers: { "Content-Type": "image/jpeg" } });
    },
  });
  const view = renderResources();
  await screen.findByText("最新学习资料");
  assert.equal(fetched, false);
  await enterViewport(".resource-cover");
  await waitFor(() =>
    assert.equal(
      view.container.querySelector(".resource-cover img")?.getAttribute("src"),
      "blob:test-icon",
    ),
  );
  assert.equal(create.mock.callCount(), 1);
  view.unmount();
  assert.equal(revoke.mock.calls[0].arguments[0], "blob:test-icon");
});

test("没有目标和采集中分别显示各自的空状态", async () => {
  mockApi({ "GET /api/v1/resources": page([], null, { has_goals: false }) });
  const firstView = renderResources();
  await screen.findByText(/创建学习目标后/);
  firstView.unmount();
  localStorage.clear();
  mockApi({ "GET /api/v1/resources": page([], null, { collecting: true }) });
  renderResources();
  await screen.findByText("AI 正在为你查找资料");
});

test("资料阅读拒绝不支持的协议、嵌入的凭证和非默认端口", async (context) => {
  const opened = context.mock.method(window, "open", () => null);
  for (const url of [
    "data:text/plain,example",
    "https://user:pass@learn.invalid/doc",
    "https://learn.invalid:8080/doc",
  ]) {
    await assert.rejects(openResource({ ...first, url }), /资料地址无效/);
  }
  assert.equal(opened.mock.callCount(), 0);
});
