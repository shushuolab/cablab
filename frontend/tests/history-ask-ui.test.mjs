import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { act, mockApi, render, screen, userEvent, waitFor } from "./helpers/browser.mjs";

const { default: HistoryAsk } = await import("../src/pages/HistoryAsk.tsx");
const { default: HistoryDetail } = await import("../src/pages/HistoryDetail.tsx");
const { useToastStore } = await import("../src/stores/toast.ts");

const responseId = "prior-answer";
const disputeId = "prior-answer-discussion";
const detailsPath = `/history/${responseId}`;
const disputeRoot = `/api/v1/disputes/${disputeId}`;
const responseRoot = `/api/v1/disputes/by-response/${responseId}`;
const attachRoot = `/api/v1/chat-attachments/dispute/${disputeId}`;
const chronology = "2026-10-07T10:00:00Z";
const question = {
  response_id: responseId,
  question_id: "question-a",
  kp_id: "aperture",
  kp_title: "光圈",
  outline_id: "photography",
  outline_domain: "摄影",
  question_type: "choice_single",
  question_content: {
    stem: "收小光圈有什么效果？",
    options: [{ label: "A", text: "景深通常变大" }],
  },
  user_answer: "A",
  standard_answer: "A",
  final_verdict: "ai_correct",
  ai_grading: { correct: true, explanation: "景深会变大。" },
  answered_at: chronology,
  is_bookmarked: false,
  is_give_up: false,
};
const message = (role, content, other = {}) => ({ role, content, timestamp: chronology, ...other });
const dispute = (...dialogue) => ({ id: disputeId, response_id: responseId, dialogue });
const baseRoutes = {
  [`GET /api/v1/history/${responseId}`]: question,
  [`GET ${attachRoot}/files`]: [],
  [`GET ${attachRoot}/materials`]: { materials: [] },
};

function mount(path = detailsPath) {
  render(
    h(
      MemoryRouter,
      { initialEntries: [path] },
      h(
        Routes,
        null,
        h(Route, { path: "/history/:id", element: h(HistoryDetail) }),
        h(Route, { path: "/history/:id/ask", element: h(HistoryAsk) }),
      ),
    ),
  );
  return userEvent.setup();
}

async function click(user, name) {
  const button = await screen.findByRole("button", { name });
  await waitFor(() => assert.equal(button.disabled, false));
  await user.click(button);
}

afterEach(() => useToastStore.setState(useToastStore.getInitialState(), true));

test("题目详情进入问一问，新会话生成欢迎语，失败的追问撤回并可原样重试", async () => {
  const greeting = message("ai", "继续讨论收小光圈和景深的关系。");
  const prompt = "解释判分依据";
  const reply = "光圈越小，景深通常越大。";
  const writes = [];
  let createRequests = 0;
  let greetingRequests = 0;
  let resolveFirst;
  const first = new Promise((resolve) => {
    resolveFirst = resolve;
  });
  mockApi({
    ...baseRoutes,
    [`GET ${responseRoot}`]: () => Response.json({ detail: "未有对话" }, { status: 404 }),
    [`POST /api/v1/disputes/from-response/${responseId}`]: () => {
      createRequests++;
      return dispute();
    },
    [`POST ${disputeRoot}/greeting`]: () => {
      greetingRequests++;
      return dispute(greeting);
    },
    [`GET ${disputeRoot}/agent-activity`]: { activity: "web_search" },
    [`POST ${disputeRoot}/chat`]: async (request) => {
      writes.push(await request.json());
      return writes.length === 1
        ? first
        : dispute(greeting, message("user", prompt), message("ai", reply));
    },
  });
  const user = mount();
  await click(user, "问一问");
  assert.ok(await screen.findByText(greeting.content));
  await click(user, prompt);
  const input = screen.getByRole("textbox");
  assert.equal(input.value, prompt);
  await user.dblClick(screen.getByRole("button", { name: "发送" }));
  assert.equal(writes.length, 1);
  assert.ok((await screen.findAllByText(prompt)).some((item) => item.matches(".dispute-bubble p")));
  assert.ok(await screen.findByText("正在查资料"));
  assert.equal(screen.getByRole("button", { name: "发送" }).disabled, true);
  await act(async () => resolveFirst(Response.json({ detail: "暂时未发送" }, { status: 409 })));
  await waitFor(() => assert.equal(useToastStore.getState().message, "暂时未发送"));
  assert.equal(document.querySelectorAll(".dispute-msg.user").length, 0);
  assert.equal(input.value, prompt);
  await click(user, "发送");
  assert.ok(await screen.findByText(reply));
  assert.equal(input.value, "");
  assert.deepEqual(
    writes.map(({ message: text }) => text),
    [prompt, prompt],
  );
  assert.ok(writes.every(({ request_id }) => /^[\da-f-]{36}$/.test(request_id)));
  assert.equal(createRequests, 1);
  assert.equal(greetingRequests, 1);
});

test("欢迎语生成失败仍可继续发言，话题结束后隐藏提示语并禁用发送", async () => {
  const prompt = "换个例子解释";
  const reply = "已结束本题讨论。";
  mockApi({
    ...baseRoutes,
    [`GET ${responseRoot}`]: dispute(),
    [`POST ${disputeRoot}/greeting`]: () =>
      Response.json({ detail: "欢迎语不可用" }, { status: 400 }),
    [`GET ${disputeRoot}/agent-activity`]: { activity: null },
    [`POST ${disputeRoot}/chat`]: async (request) => {
      assert.equal((await request.json()).message, prompt);
      return dispute(message("user", prompt), message("ai", reply, { off_topic: true }));
    },
  });
  const user = mount(`${detailsPath}/ask`);
  await click(user, prompt);
  await click(user, "发送");
  assert.ok(await screen.findByText(reply));
  assert.equal(Boolean(screen.queryByRole("button", { name: prompt })), false);
  assert.equal(screen.getByRole("textbox").disabled, true);
  assert.equal(screen.getByRole("button", { name: "发送" }).disabled, true);
});

test("问一问首次加载失败显示重试，重试恢复原话题且不新建会话", async () => {
  const prompt = "以前答过的问题";
  const reply = "已经保存的答疑";
  let requests = 0;
  mockApi({
    ...baseRoutes,
    [`GET ${responseRoot}`]: () =>
      ++requests === 1
        ? Response.json({ detail: "暂不可读取对话" }, { status: 400 })
        : dispute(message("user", prompt), message("ai", reply)),
  });
  const user = mount(`${detailsPath}/ask`);
  assert.ok(await screen.findByText("题目答疑加载失败"));
  assert.equal(Boolean(screen.queryByText("加载中...")), false);
  await click(user, "重新加载");
  assert.ok(await screen.findByText(reply));
  assert.ok(screen.getByText(prompt));
  assert.equal(requests, 2);
});
