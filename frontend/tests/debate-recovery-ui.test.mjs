import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter, Route, Routes, useParams } from "react-router-dom";
import {
  fireEvent,
  mockApi,
  render,
  screen,
  userEvent,
  waitFor,
  within,
} from "./helpers/browser.mjs";

const { default: Debate } = await import("../src/pages/Debate.tsx");
const { default: DebateLibrary } = await import("../src/pages/DebateLibrary.tsx");
const { useToastStore } = await import("../src/stores/toast.ts");

const api = "/api/v1/debates";
const room = `${api}/fixture`;
const title = "初创项目应该采用微服务吗？";
const topic = {
  suitable: true,
  reason: "",
  title,
  context: "五人团队正在验证产品。",
  pro_position: "优先采用微服务",
  con_position: "先保留单体结构",
  boundaries: ["考虑未来半年的维护成本", "团队规模固定"],
  kp_ids: ["deployment"],
  knowledge_points: [{ id: "deployment", title: "独立部署" }],
  facts: [],
};
const judgment = {
  impact: 2,
  reason: "结合了团队人力与部署代价。",
  balance: 20,
  evidence_message_ids: [],
  verification: { findings: "已核对项目规模前提。", verdict: "supported", sources: [] },
};

function session(overrides = {}) {
  return {
    id: "fixture",
    outline_id: "architecture",
    goal_name: "软件架构",
    custom_title: null,
    status: "ready",
    phase: "choosing",
    topic,
    round_limit: 3,
    round_number: 1,
    scored_turns: 0,
    scores: { pro: 0, con: 0 },
    score_events: [],
    user_side: null,
    user_mascot: "glyph",
    opponent_mascot: "fold",
    opponent_level: "standard",
    sources: [],
    balance: 0,
    winner: null,
    finish_reason: null,
    match_point: null,
    assists_remaining: 2,
    error: null,
    recap: null,
    messages: [],
    created_at: "2026-11-01T00:00:00Z",
    ...overrides,
  };
}

function failure(detail) {
  return Response.json({ detail }, { status: 503 });
}

function OutlineDestination() {
  const { outlineId } = useParams();
  return h("h1", null, `返回目标 ${outlineId}`);
}

function mount(path = "/scenes/debate/fixture") {
  render(
    h(
      MemoryRouter,
      { initialEntries: [path] },
      h(
        Routes,
        null,
        h(Route, { path: "/scenes/debate/library", element: h(DebateLibrary) }),
        h(Route, { path: "/scenes/debate/:debateId", element: h(Debate) }),
        h(Route, { path: "/outlines/:outlineId", element: h(OutlineDestination) }),
      ),
    ),
  );
  return userEvent.setup();
}

test("an interrupted preparation and a failed reply resume without duplicating the turn", async (t) => {
  const matchMedia = window.matchMedia;
  t.mock.method(window, "matchMedia", (media) => ({
    ...matchMedia(media),
    matches: media.includes("reduced-motion"),
  }));
  const early = {
    id: "early",
    sequence: 1,
    side: "con",
    origin: "opponent",
    content: "小团队缺少专职运维。",
    judgment: null,
  };
  const statement = "服务有不同的发布周期，拆分能降低互相等待的成本。";
  let current = session({
    status: "preparing",
    phase: "researching",
    topic: null,
    error: "查阅资料已中断",
  });
  const replies = [];
  const history = [];
  const firstResponse = Promise.withResolvers();
  mockApi({
    [`GET ${room}`]: () => current,
    [`POST ${room}/retry`]: () => {
      assert.equal(current.error, "查阅资料已中断");
      current = session();
      return current;
    },
    [`POST ${room}/start`]: async (request) => {
      assert.deepEqual(await request.json(), { side: "pro", opponent_level: "standard" });
      current = {
        ...current,
        status: "active",
        phase: "awaiting_user",
        user_side: "pro",
        messages: [early],
      };
      return current;
    },
    [`POST ${room}/messages`]: async (request) => {
      const data = await request.json();
      replies.push(data);
      if (replies.length === 1) return firstResponse.promise;
      current = {
        ...current,
        messages: [
          ...current.messages,
          {
            id: "reply",
            sequence: 2,
            side: "pro",
            origin: "user",
            content: data.content,
            judgment,
          },
        ],
        score_events: [{ id: "score-2", sequence: 2, side: "pro", points: 2 }],
      };
      return current;
    },
    [`GET ${room}/messages`]: (_request, url) => {
      const before = url.searchParams.get("before");
      history.push(before);
      if (before) return { messages: [early], has_more: false };
      return { messages: [current.messages[1]], has_more: true };
    },
  });
  const user = mount();
  assert.ok(await screen.findByText("正在查阅资料"));
  await user.click(screen.getByRole("button", { name: "重试继续" }));
  const start = await screen.findByRole("button", { name: "以正方开始" });
  await waitFor(() => assert.equal(start.disabled, false));
  await user.click(start);
  assert.ok(await screen.findByText(early.content));
  const input = screen.getByRole("textbox");
  fireEvent.change(input, { target: { value: statement } });
  await user.dblClick(screen.getByRole("button", { name: "发送" }));
  await waitFor(() => assert.equal(replies.length, 1));
  assert.ok(screen.getByRole("button", { name: "发送" }).disabled);
  assert.equal(input.value, "");
  firstResponse.resolve(failure("裁判暂时不可用"));
  assert.ok(await screen.findByText("AI 服务暂时不可用，请稍后重试"));
  assert.equal(input.value, statement);
  await user.click(screen.getByRole("button", { name: "发送" }));
  assert.ok(await screen.findByText("你领先 2 分"));
  assert.equal(input.value, "");
  assert.equal(replies.length, 2);
  assert.ok(replies[0].request_id);
  assert.deepEqual(replies[0], replies[1]);
  await user.click(screen.getByRole("button", { name: /查看裁判点评/ }));
  const review = within(screen.getByRole("dialog", { name: "裁判点评" }));
  assert.ok(review.getByText(judgment.reason));
  assert.ok(review.getByText(judgment.verification.findings));
  await user.click(review.getByRole("button", { name: "关闭" }));
  await user.click(screen.getByRole("button", { name: "查看记录" }));
  const records = within(screen.getByRole("dialog", { name: "交锋记录" }));
  await user.click(await records.findByRole("button", { name: "查看更早的发言" }));
  assert.ok(await records.findByText(early.content));
  assert.deepEqual(history, [null, "2"]);
  await user.click(records.getByRole("button", { name: "返回" }));
  assert.ok(screen.queryByRole("dialog") === null);
});

test("custom debate setup saves edited discussion bounds before opening stance selection", async () => {
  let current = session({ custom_title: title, round_limit: 7, phase: "editing" });
  const requests = [];
  mockApi({
    [`GET ${room}`]: () => current,
    [`PUT ${room}/setup`]: async (request) => {
      const data = await request.json();
      requests.push(data);
      current = {
        ...current,
        phase: "choosing",
        topic: { ...current.topic, ...data },
        sources: [
          { url: "https://example.org/article", title: "公开设计资料", fact: "章节一" },
          { url: "javascript:void(0)", title: "不可用的来源", fact: "未知" },
        ],
      };
      return current;
    },
  });
  const user = mount();
  assert.ok(await screen.findByRole("heading", { name: "完善场景" }));
  assert.ok(screen.getByText(title));
  fireEvent.change(screen.getByRole("textbox", { name: "本场场景" }), {
    target: { value: " 系统迁移计划只有三个月。 " },
  });
  await user.click(screen.getByRole("button", { name: "移除边界 2" }));
  await user.click(screen.getByRole("button", { name: /添加边界/ }));
  assert.ok(screen.getByRole("button", { name: "确认并选边" }).disabled);
  fireEvent.change(screen.getByRole("textbox", { name: "讨论边界 2" }), {
    target: { value: " 仅讨论应用部署 " },
  });
  await user.dblClick(screen.getByRole("button", { name: "确认并选边" }));
  assert.ok(await screen.findByRole("heading", { name: "选择你的立场" }));
  assert.deepEqual(requests, [
    { context: "系统迁移计划只有三个月。", boundaries: [topic.boundaries[0], "仅讨论应用部署"] },
  ]);
  await user.click(screen.getByRole("button", { name: /查看完整情境与讨论范围/ }));
  const details = within(screen.getByRole("dialog", { name: "辩题说明" }));
  assert.ok(details.getByText("系统迁移计划只有三个月。"));
  assert.equal(
    details.getByRole("link", { name: "公开设计资料" }).href,
    "https://example.org/article",
  );
  assert.equal(details.getByText("不可用的来源").getAttribute("href"), null);
});

test("a legacy match keeps its last-response rule and retries AI assistance without consuming additional turns", async (t) => {
  t.after(() => useToastStore.setState(useToastStore.getInitialState()));
  let current = session({
    status: "active",
    phase: "awaiting_user",
    round_limit: null,
    round_number: null,
    user_side: "con",
    match_point: "pro",
    assists_remaining: 1,
  });
  const attempts = [];
  mockApi({
    [`GET ${room}`]: () => current,
    [`POST ${room}/assist`]: async (request) => {
      attempts.push(await request.json());
      if (attempts.length === 1) return Response.json({ detail: "帮忙暂不可用" }, { status: 429 });
      current = {
        ...current,
        assists_remaining: 0,
        messages: [
          {
            id: "help",
            side: "con",
            sequence: 1,
            origin: "assist",
            content: "先补上人力成本的对照。",
            judgment: null,
          },
        ],
      };
      return current;
    },
  });
  const user = mount();
  assert.ok(await screen.findByText(/最后一次回应机会/));
  await user.click(screen.getByRole("button", { name: "辩论规则" }));
  const rules = within(screen.getByRole("dialog", { name: "辩论规则" }));
  assert.ok(rules.getByRole("heading", { name: "赛点与最后回应" }));
  await user.click(rules.getByRole("button", { name: "关闭" }));
  await user.click(screen.getByRole("button", { name: /AI 帮忙 · 剩 1 次/ }));
  await waitFor(() => assert.equal(useToastStore.getState().message, "帮忙暂不可用"));
  assert.ok(screen.queryByRole("alert") === null);
  await user.click(screen.getByRole("button", { name: /AI 帮忙 · 剩 1 次/ }));
  assert.ok(await screen.findByText("先补上人力成本的对照。"));
  assert.ok(screen.getByText("AI 帮忙", { exact: true }));
  assert.equal(screen.getByRole("button", { name: /AI 帮忙 · 剩 0 次/ }).disabled, true);
  assert.equal(attempts.length, 2);
  assert.ok(attempts[0].request_id);
  assert.deepEqual(attempts[0], attempts[1]);
});

test("library deduplicates pagination, retries a failed deletion and returns from saved review", async () => {
  const open = session({
    id: "to-delete",
    status: "active",
    phase: "awaiting_user",
    user_side: "pro",
    topic: { ...topic, title: "尚在讨论的方案" },
  });
  const preparing = session({
    id: "preparing",
    status: "preparing",
    phase: "polishing",
    topic: null,
    custom_title: "等待校验的题目",
  });
  const edit = session({
    id: "editing",
    phase: "editing",
    topic: null,
    custom_title: "准备完善的自定题",
  });
  const review = session({
    id: "finished",
    status: "finished",
    phase: "finished",
    user_side: "con",
    winner: "con",
    finish_reason: "round_limit",
    round_limit: 5,
    scored_turns: 10,
    score_events: [{ id: "last", side: "con", points: 2, sequence: 10 }],
    recap: {
      key_argument: "人力约束决定了拆分时机。",
      improvement: "补充维护成本的证据。",
      takeaway: "技术选型需要结合场景。",
      learning_items: [{ kp_id: "deployment", summary: "独立部署的成本" }],
    },
  });
  const pages = [];
  let deletes = 0;
  let deleted = false;
  let failFirstPage = true;
  mockApi({
    [`GET ${api}`]: (_request, url) => {
      const category = url.searchParams.get("category");
      const offset = Number(url.searchParams.get("offset"));
      assert.equal(url.searchParams.get("limit"), "20");
      pages.push([category, offset]);
      if (failFirstPage) {
        failFirstPage = false;
        return failure("记录暂不可用");
      }
      if (category === "finished") return { sessions: [review], has_more: false };
      if (deleted) return { sessions: [preparing, edit], has_more: false };
      return offset
        ? { sessions: [preparing, edit], has_more: false }
        : { sessions: [open, preparing], has_more: true };
    },
    [`DELETE ${api}/${open.id}`]: () => {
      if (++deletes === 1) return failure("删除操作失败");
      deleted = true;
      return new Response(null, { status: 204 });
    },
    [`GET ${api}/${review.id}`]: review,
  });
  const user = mount("/scenes/debate/library");
  await user.click(await screen.findByRole("button", { name: "重新加载" }));
  await user.click(await screen.findByRole("button", { name: "加载更多" }));
  assert.ok(await screen.findByRole("button", { name: /准备完善的自定题，待完善场景/ }));
  assert.equal(screen.getAllByRole("button", { name: /等待校验的题目，辩题准备中/ }).length, 1);
  assert.deepEqual(pages, [
    ["ongoing", 0],
    ["ongoing", 0],
    ["ongoing", 2],
  ]);
  const record = screen.getByRole("button", { name: /尚在讨论的方案，交锋中/ });
  fireEvent.pointerDown(record, { button: 0, clientX: 18, clientY: 18 });
  assert.equal(record.dataset.pressed, "true");
  fireEvent.pointerMove(record, { clientX: 18, clientY: 70 });
  fireEvent.pointerUp(record, { button: 0 });
  fireEvent.click(record, { detail: 1 });
  assert.equal(record.dataset.pressed, "false");
  assert.ok(screen.getByRole("heading", { name: "我的辩论" }));
  fireEvent.keyDown(record, { key: "Delete" });
  const deletion = () => within(screen.getByRole("alertdialog", { name: "删除这场辩论？" }));
  await user.click(deletion().getByRole("button", { name: "取消" }));
  assert.equal(deletes, 0);
  fireEvent.keyDown(record, { key: "Delete" });
  await user.click(deletion().getByRole("button", { name: "删除" }));
  assert.ok(await deletion().findByText("删除失败，请稍后重试"));
  assert.ok(screen.getByText("尚在讨论的方案", { selector: "strong" }));
  await user.click(deletion().getByRole("button", { name: "删除" }));
  await waitFor(() => assert.ok(screen.queryByRole("button", { name: /尚在讨论的方案/ }) === null));
  assert.equal(deletes, 2);
  assert.deepEqual(pages.at(-1), ["ongoing", 0]);
  await user.click(screen.getByRole("tab", { name: "已完成" }));
  await user.click(await screen.findByRole("button", { name: /初创项目.*本场获胜/ }));
  assert.ok(await screen.findByRole("heading", { name: "本场复盘" }));
  assert.ok(screen.getByText(review.recap.key_argument));
  assert.ok(screen.getByRole("heading", { name: "你赢得了本场辩论" }));
  await user.click(screen.getByRole("button", { name: "返回场景" }));
  await waitFor(() =>
    assert.equal(screen.getByRole("tab", { name: "已完成" }).getAttribute("aria-selected"), "true"),
  );
  await user.click(await screen.findByRole("button", { name: /初创项目.*本场获胜/ }));
  await user.click(await screen.findByRole("button", { name: "独立部署" }));
  assert.ok(screen.getByRole("heading", { name: "返回目标 architecture" }));
});
