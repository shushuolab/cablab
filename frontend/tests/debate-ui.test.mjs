import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { mockApi, render, screen, userEvent, waitFor, within } from "./helpers/browser.mjs";

const { default: Debate } = await import("../src/pages/Debate.tsx");
const { useToastStore } = await import("../src/stores/toast.ts");

const base = "/api/v1/debates";
const match = "ready-match";
const topic = {
  suitable: true,
  title: "应先练习还是先学习理论？",
  context: "摄影新手安排一小时练习。",
  pro_position: "先练习",
  con_position: "先学习理论",
  boundaries: ["限定新手入门"],
  kp_ids: ["aperture"],
  facts: [],
};
const fixture = {
  id: match,
  outline_id: "photography",
  goal_name: "摄影",
  custom_title: null,
  round_limit: 3,
  round_number: 1,
  scored_turns: 0,
  score_events: [],
  scores: { pro: 0, con: 0 },
  status: "ready",
  phase: "awaiting_start",
  user_side: null,
  user_mascot: "fold",
  opponent_mascot: "glyph",
  opponent_level: "standard",
  topic,
  sources: [],
  balance: 0,
  match_point: null,
  winner: null,
  finish_reason: null,
  assists_remaining: 2,
  error: null,
  recap: null,
  messages: [],
  created_at: "2026-11-01T10:00:00Z",
};

function routes(extra) {
  return {
    "GET /api/v1/outlines": {
      outlines: [
        { id: "archived", domain: "旧目标", status: "archived", kp_stats: { total: 20 } },
        { id: "photography", domain: "摄影", status: "active", kp_stats: { total: 4 } },
      ],
    },
    ...extra,
  };
}

function renderDebate(path = "/scenes/debate") {
  render(
    h(
      MemoryRouter,
      { initialEntries: [path] },
      h(
        Routes,
        null,
        h(Route, { path: "/scenes/debate", element: h(Debate) }),
        h(Route, { path: "/scenes/debate/:debateId", element: h(Debate) }),
      ),
    ),
  );
  return userEvent.setup();
}

async function clickReady(user, name, scope = screen) {
  const button = await scope.findByRole("button", { name });
  await waitFor(() => assert.equal(button.disabled, false));
  await user.click(button);
}

afterEach(() => useToastStore.setState(useToastStore.getInitialState()));

test("AI topic creation honors requested rounds, stance and difficulty before opening conversation", async () => {
  let current = fixture;
  let creations = 0;
  let starts = 0;
  const opening = {
    id: "opening",
    sequence: 1,
    side: "pro",
    origin: "opponent",
    content: "先练习可暴露问题。",
    judgment: null,
  };
  mockApi(
    routes({
      [`POST ${base}`]: async (request) => {
        creations++;
        const data = await request.json();
        assert.equal(data.outline_id, "photography");
        assert.equal(data.round_limit, 3);
        assert.ok(data.request_id);
        assert.equal(data.custom_title, undefined);
        return current;
      },
      [`GET ${base}/${match}`]: () => current,
      [`POST ${base}/${match}/start`]: async (request) => {
        starts++;
        assert.deepEqual(await request.json(), { side: "con", opponent_level: "expert" });
        current = {
          ...current,
          status: "active",
          phase: "awaiting_user",
          user_side: "con",
          messages: [opening],
        };
        return current;
      },
    }),
  );
  const user = renderDebate();
  await clickReady(user, "3 轮");
  assert.ok(screen.queryByRole("button", { name: /旧目标/ }) === null);
  await clickReady(user, /生成辩题/);
  assert.ok(await screen.findByRole("heading", { name: "选择你的立场" }));
  await clickReady(user, /查看完整情境/);
  const details = within(screen.getByRole("dialog", { name: "辩题说明" }));
  assert.ok(details.getByText(topic.context));
  assert.ok(details.getByText(topic.boundaries[0]));
  await user.click(details.getByRole("button", { name: "关闭" }));
  await clickReady(
    user,
    /反方.*先学习理论/,
    within(screen.getByRole("group", { name: "选择立场" })),
  );
  await clickReady(user, "高手");
  await clickReady(user, "以反方开始");
  assert.ok(await screen.findByText(opening.content));
  assert.ok(screen.getByRole("button", { name: /AI 帮忙 · 剩 2 次/ }));
  assert.equal(creations, 1);
  assert.equal(starts, 1);
});

test("custom topic preserves the text and request after rate limiting and shows a replacement suggestion", async () => {
  const title = "人人都应优先练习摄影吗？";
  const suggestion = "零基础学习摄影时，是否应先练习？";
  const attempts = [];
  mockApi(
    routes({
      [`POST ${base}`]: async (request) => {
        attempts.push(await request.json());
        if (attempts.length === 1) return Response.json({ detail: "请稍后再试" }, { status: 429 });
        return { id: match };
      },
      [`GET ${base}/${match}`]: {
        ...fixture,
        status: "unsupported",
        custom_title: title,
        round_limit: 7,
        topic: {
          ...topic,
          suitable: false,
          reason: "需要限定学习者的情况",
          suggested_title: suggestion,
        },
      },
    }),
  );
  const user = renderDebate();
  await clickReady(user, "自己出题");
  const form = await screen.findByRole("textbox", { name: "填写辩题" });
  assert.equal(screen.getByRole("button", { name: /校验并完善/ }).disabled, true);
  await user.type(form, title);
  await clickReady(user, "7 轮");
  await clickReady(user, /校验并完善/);
  await waitFor(() => assert.equal(useToastStore.getState().message, "请稍后再试"));
  assert.equal(form.value, title);
  await clickReady(user, /校验并完善/);
  assert.ok(await screen.findByText("需要限定学习者的情况"));
  await clickReady(user, "采用建议");
  assert.equal(screen.getByRole("textbox", { name: "填写辩题" }).value, suggestion);
  assert.equal(attempts.length, 2);
  assert.equal(attempts[0].round_limit, 7);
  assert.equal(attempts[0].custom_title, title);
  assert.deepEqual(attempts[0], attempts[1]);
});

test("conceding from a resumed match can be cancelled and only ends on confirmation", async () => {
  let current = { ...fixture, status: "active", phase: "awaiting_user", user_side: "pro" };
  let conceded = 0;
  mockApi(
    routes({
      [`GET ${base}/${match}`]: () => current,
      [`POST ${base}/${match}/concede`]: () => {
        conceded++;
        current = {
          ...current,
          status: "finished",
          phase: "finished",
          winner: "con",
          finish_reason: "conceded",
          recap: {
            key_argument: "保留练习反馈。",
            improvement: "明确讨论范围。",
            takeaway: "迁移需要复盘。",
            learning_items: [],
          },
        };
        return current;
      },
    }),
  );
  const user = renderDebate(`/scenes/debate/${match}`);
  await clickReady(user, "认输");
  await clickReady(user, "继续辩论", within(screen.getByRole("alertdialog")));
  assert.equal(conceded, 0);
  assert.ok(screen.getByText("轮到你回应"));
  await clickReady(user, "认输");
  await clickReady(user, "认输并复盘", within(screen.getByRole("alertdialog")));
  assert.ok(await screen.findByRole("heading", { name: "本场复盘" }));
  assert.ok(screen.getByText(/你已认输 · 反方获胜/));
  assert.ok(screen.getByText("明确讨论范围。"));
  assert.ok(screen.queryByRole("button", { name: "认输" }) === null);
  assert.equal(conceded, 1);
});
