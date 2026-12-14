import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter, Route, Routes, useParams } from "react-router-dom";
import { mockApi, render, screen, userEvent, waitFor, within } from "./helpers/browser.mjs";

const { default: LearningSession } = await import("../src/pages/LearningSession.tsx");
const { useKnowledgeCardStore } = await import("../src/stores/knowledgeCard.ts");
const { useSessionStore } = await import("../src/stores/session.ts");

const session = {
  id: "review-session",
  plan_id: "review-plan",
  user_id: "learner",
  type: "normal",
  status: "in_progress",
  current_index: 0,
  total_questions: 2,
  completed_count: 0,
  overview: { new_count: 1, review_count: 1, estimated_minutes: 5 },
};

function question(number, stem, overrides = {}) {
  return {
    question_id: `question-${number}`,
    kp_id: `kp-${number}`,
    kp_title: `考点 ${number}`,
    type: "choice_single",
    content: {
      stem,
      options: [
        { label: "A", text: "更长的复习间隔" },
        { label: "B", text: "无须复习" },
      ],
    },
    question_index: number,
    total_questions: session.total_questions,
    ...overrides,
  };
}

function grading(number, answer, completed) {
  return {
    response_id: `response-${number}`,
    question_id: `question-${number}`,
    is_correct: answer === "A",
    final_verdict: answer === null ? "gave_up" : answer === "A" ? "ai_correct" : "ai_incorrect",
    ai_grading: { correct: answer === "A", explanation: "主动提取有助于巩固记忆。" },
    standard_answer: "A",
    user_answer: answer,
    explanation_status: "ready",
    is_bookmarked: false,
    current_index: number,
    total_questions: session.total_questions,
    session_completed: completed,
    learning_result: null,
  };
}

function sessionRoutes() {
  const base = "/api/v1/sessions/review-session";
  return {
    "POST /api/v1/sessions": async (request) => {
      assert.deepEqual(await request.json(), { plan_id: "review-plan", type: "normal" });
      return session;
    },
    [`GET ${base}/cards`]: { session, cards: [] },
    [`POST ${base}/question-observation`]: async (request) => {
      const body = await request.json();
      assert.match(body.question_id, /^question-/);
      assert.equal(body.assisted, false, "reading an unanswered question is unassisted");
      return { assisted: false };
    },
    "GET /api/v1/knowledge-cards/kp-1": { status: "not_generated", card: null },
    "GET /api/v1/knowledge-cards/kp-2": { status: "not_generated", card: null },
    "GET /api/v1/chat-attachments/card/kp-1/files": [],
    "GET /api/v1/chat-attachments/card/kp-1/materials": { materials: [] },
    "GET /api/v1/chat-attachments/card/kp-2/files": [],
    "GET /api/v1/chat-attachments/card/kp-2/materials": { materials: [] },
  };
}

function summaryEndpoint(number) {
  const id = `dispute-${number}`;
  const path = `/api/v1/chat-attachments/dispute/${id}`;
  return {
    [`GET /api/v1/disputes/by-response/response-${number}`]: {
      id,
      response_id: `response-${number}`,
      dialogue: [{ role: "ai", content: "可以继续问我。", timestamp: "2026-11-01T00:00:00Z" }],
    },
    [`GET ${path}/files`]: [],
    [`GET ${path}/materials`]: { materials: [] },
  };
}

function SummaryDestination() {
  return h("h1", null, `练习小结 ${useParams().id}`);
}

function renderSession(path = "/learn?plan_id=review-plan") {
  render(
    h(
      MemoryRouter,
      { initialEntries: [path] },
      h(
        Routes,
        null,
        h(Route, { path: "/learn", element: h(LearningSession) }),
        h(Route, { path: "/learn/summary/:id", element: h(SummaryDestination) }),
        h(Route, { path: "/", element: h("h1", null, "学习首页") }),
      ),
    ),
  );
  return userEvent.setup();
}

async function clickReady(user, name) {
  const button = await screen.findByRole("button", { name });
  await waitFor(() => assert.equal(button.disabled, false));
  await user.click(button);
}

afterEach(() => {
  useSessionStore.getState().reset();
  useKnowledgeCardStore.getState().resetTimers();
  useKnowledgeCardStore.setState(useKnowledgeCardStore.getInitialState());
});

test("题面和知识面共用练习页底部的 AI 内容提示", async () => {
  mockApi({
    ...sessionRoutes(),
    "GET /api/v1/sessions/review-session/next-question-poll": question(1, "练习题"),
    "POST /api/v1/knowledge-cards/kp-1/generate": { status: "generating", card: null },
  });
  const user = renderSession("/learn?plan_id=review-plan&auto_start=1");
  await clickReady(user, "翻到知识卡");
  assert.ok(await screen.findByText("知识点答疑"));
  const navigation = screen.getByRole("navigation", { name: "题目导航" });
  assert.deepEqual(screen.getAllByText("内容由AI生成"), [
    within(navigation).getByText("内容由AI生成"),
  ]);
});

for (const fixture of [
  {
    type: "choice_single",
    content: {
      options: [
        { label: "A", text: "正确选项" },
        { label: "B", text: "其他选项" },
      ],
    },
    standard: "A",
    expected: "正确选项",
  },
  { type: "true_false", content: {}, standard: "true", expected: "正确" },
  {
    type: "classification",
    content: {
      items: [
        { id: "segment", text: "Segment 级别的分段互斥" },
        { id: "cas", text: "CAS 配合桶头节点锁" },
      ],
      categories: [
        { id: "jdk7", text: "JDK7 模型" },
        { id: "jdk8", text: "JDK8 模型" },
      ],
    },
    standard: { segment: "jdk7", cas: "jdk8" },
    expected: "正确归类",
  },
  {
    type: "sequence",
    content: {
      items: [
        { id: "random", text: "随机分组" },
        { id: "experiment", text: "实施实验" },
      ],
    },
    standard: ["random", "experiment"],
    expected: "正确顺序",
  },
  {
    type: "locate_correct",
    content: {
      segments: [{ id: "claim", text: "相关即因果" }],
      corrections: [{ id: "fix", text: "仍需因果验证" }],
    },
    standard: { segment_id: "claim", option_id: "fix" },
    expected: "问题原句",
  },
]) {
  test(`${fixture.type}: giving up directly reveals the correct answer and keeps it on card return`, async () => {
    const initial = question(1, "本题要求", {
      type: fixture.type,
      content: { stem: "本题要求", ...fixture.content },
    });
    let current = 0,
      submissions = 0;
    mockApi({
      ...sessionRoutes(),
      ...summaryEndpoint(1),
      "GET /api/v1/sessions/review-session/next-question-poll": () =>
        current === 0 ? initial : question(2, "下一张练习卡片"),
      "POST /api/v1/sessions/review-session/answer": async (request) => {
        const body = await request.json();
        assert.equal(body.is_give_up, true);
        assert.equal(body.user_answer, null);
        submissions++;
        return {
          ...grading(1, null, false),
          standard_answer: fixture.standard,
          is_correct: false,
          user_answer: null,
        };
      },
      "POST /api/v1/sessions/review-session/navigate": async (request) => {
        assert.deepEqual(await request.json(), { index: 1 });
        current = 1;
        return { ...session, current_index: 1, completed_count: 1 };
      },
    });
    const user = renderSession("/learn?plan_id=review-plan&auto_start=1");
    await clickReady(user, "不知道");
    const shown = () =>
      within(document.querySelector(".question-pager-page:not(.pager-preview) .question-card"));
    assert.ok(await shown().findByText(fixture.expected));
    assert.equal(
      document.querySelector(".question-pager-page:not(.pager-preview) .verdict-text").textContent,
      "答错了",
    );
    assert.ok(
      document.querySelector(
        ".question-pager-page:not(.pager-preview) .grading-result.is-incorrect",
      ),
    );
    assert.equal(document.querySelectorAll(".pip.gave-up").length, 0);
    assert.equal(document.querySelectorAll(".pip.incorrect").length, 1);
    assert.equal(
      document.querySelector(".question-pager-page:not(.pager-preview) .qi-answer-state"),
      null,
    );
    assert.equal(useSessionStore.getState().step.grading.final_verdict, "gave_up");
    assert.equal(useSessionStore.getState().step.grading.user_answer, null);
    if (fixture.type === "classification") {
      assert.ok(
        shown()
          .getByRole("region", { name: "JDK7 模型" })
          .textContent.includes("Segment 级别的分段互斥"),
      );
      assert.ok(
        shown()
          .getByRole("region", { name: "JDK8 模型" })
          .textContent.includes("CAS 配合桶头节点锁"),
      );
    }
    if (fixture.type === "sequence" || fixture.type === "locate_correct") {
      const labels = shown()
        .getAllByRole("img", { name: "正确答案" })
        .map((mark) => mark.nextElementSibling.textContent);
      assert.deepEqual(
        labels,
        fixture.type === "sequence" ? ["随机分组", "实施实验"] : ["相关即因果", "仍需因果验证"],
      );
      assert.equal(shown().queryByRole("img", { name: "你的错选" }), null);
    }
    const panel = within(
      document.querySelector(".question-pager-page:not(.pager-preview) .answer-line"),
    );
    assert.ok(panel.getByText("标准答案"));
    if (fixture.type === "sequence") {
      assert.deepEqual(
        panel
          .getAllByRole("listitem")
          .map((row) => row.querySelector(".qi-review-line > :last-child").textContent),
        ["随机分组", "实施实验"],
      );
    } else if (fixture.type === "locate_correct") {
      assert.ok(within(panel.getByRole("region", { name: "问题原句" })).getByText("相关即因果"));
      assert.ok(within(panel.getByRole("region", { name: "修正方式" })).getByText("仍需因果验证"));
    } else if (fixture.type === "classification") {
      assert.ok(
        within(panel.getByRole("region", { name: "JDK7 模型" })).getByText(
          "Segment 级别的分段互斥",
        ),
      );
    }
    await clickReady(user, "下一题");
    await screen.findByText("下一张练习卡片");
    await clickReady(user, "上一题");
    assert.ok(shown().getByText(fixture.expected));
    assert.equal(
      document.querySelector(".question-pager-page:not(.pager-preview) .verdict-text").textContent,
      "答错了",
    );
    assert.equal(submissions, 1);
  });
}

test("the learning overview starts a session, submits each answer once and routes to its summary", async () => {
  const questions = [
    question(1, "复习成功两次后如何安排？"),
    question(2, "主动提取应该什么时候进行？"),
  ];
  let current = 0;
  const answers = [];
  mockApi({
    ...sessionRoutes(),
    ...summaryEndpoint(1),
    ...summaryEndpoint(2),
    "GET /api/v1/sessions/review-session/next-question-poll": () => questions[current],
    "POST /api/v1/sessions/review-session/navigate": async (request) => {
      const { index } = await request.json();
      assert.equal(index, 1);
      current = index;
      return { ...session, current_index: current, completed_count: answers.length };
    },
    "POST /api/v1/sessions/review-session/answer": async (request) => {
      const answer = await request.json();
      answers.push(answer);
      return grading(current + 1, answer.user_answer, current === 1);
    },
  });
  const user = renderSession();
  assert.ok(await screen.findByRole("heading", { name: "准备学习" }));
  assert.ok(screen.getByText("5m"));
  await clickReady(user, "开始学习");
  assert.ok(await screen.findByText(questions[0].content.stem));
  await user.dblClick(screen.getByRole("button", { name: "更长的复习间隔" }));
  await waitFor(() =>
    assert.deepEqual(
      answers.map(({ question_id, user_answer }) => [question_id, user_answer]),
      [["question-1", "A"]],
    ),
  );
  await clickReady(user, "下一题");
  assert.ok(await screen.findByText(questions[1].content.stem));
  await clickReady(user, "不知道");
  await clickReady(user, "查看小结");
  assert.ok(screen.getByRole("heading", { name: "练习小结 review-session" }));
  assert.deepEqual(
    answers.map(({ question_id, user_answer, is_give_up }) => [
      question_id,
      user_answer,
      is_give_up,
    ]),
    [
      ["question-1", "A", false],
      ["question-2", null, true],
    ],
  );
  assert.equal(useSessionStore.getState().step.type, "idle");
});

test("a failed regeneration preserves the active question and reuses the same idempotency key", async () => {
  const initial = question(1, "原始问题");
  const replacement = question(1, "替换后的问题", { question_id: "question-regenerated" });
  const requestIds = [];
  mockApi({
    ...sessionRoutes(),
    "GET /api/v1/sessions/review-session/next-question-poll": initial,
    "POST /api/v1/sessions/review-session/regenerate-question": async (request) => {
      const { question_id, request_id } = await request.json();
      assert.equal(question_id, initial.question_id);
      requestIds.push(request_id);
      return requestIds.length === 1
        ? Response.json({ detail: "正在生成，请稍后" }, { status: 409 })
        : replacement;
    },
  });
  const user = renderSession("/learn?plan_id=review-plan&auto_start=1");
  assert.ok(await screen.findByText("原始问题"));
  await clickReady(user, "换一题");
  assert.ok(await screen.findByText("正在生成，请稍后"));
  assert.ok(screen.getByText("原始问题"));
  await clickReady(user, "换一题");
  assert.ok(await screen.findByText("替换后的问题"));
  assert.ok(screen.queryByText("原始问题") === null);
  assert.equal(requestIds.length, 2);
  assert.ok(requestIds[0]);
  assert.equal(requestIds[0], requestIds[1]);
});

test("resume keeps unanswered cards and asks for explicit completion before navigating", async () => {
  const current = { ...session, current_index: 1 };
  const last = question(2, "尚未完成的第二题");
  let completeCount = 0;
  mockApi({
    ...sessionRoutes(),
    "GET /api/v1/sessions/review-session/cards": {
      session: current,
      cards: [{ index: 1, question: last, grading: null, user_answer: null }],
    },
    "GET /api/v1/sessions/review-session/next-question-poll": last,
    "POST /api/v1/sessions/review-session/complete": () => {
      completeCount++;
      return { ...current, status: "completed" };
    },
  });
  const user = renderSession("/learn?session_id=review-session");
  assert.ok(await screen.findByText(last.content.stem));
  await clickReady(user, "完成");
  const dialog = screen.getByRole("alertdialog", { name: "还有 2 题未答" });
  assert.ok(within(dialog).getByRole("button", { name: "返回补答" }));
  assert.equal(completeCount, 0);
  await user.click(within(dialog).getByRole("button", { name: "结束练习" }));
  assert.ok(await screen.findByRole("heading", { name: "练习小结 review-session" }));
  assert.equal(completeCount, 1);
});

test("request failures and absent plans expose a route back to learning home", async () => {
  mockApi({
    "POST /api/v1/sessions": () => Response.json({ detail: "没有当天的学习计划" }, { status: 404 }),
  });
  const user = renderSession();
  assert.ok(await screen.findByText("没有当天的学习计划"));
  await clickReady(user, "返回首页");
  assert.ok(screen.getByRole("heading", { name: "学习首页" }));
});

test("opening learning without a plan never creates a session", async () => {
  const user = renderSession("/learn");
  assert.ok(screen.getByText("未选择学习计划。"));
  await clickReady(user, "退出练习");
  assert.ok(screen.getByRole("heading", { name: "学习首页" }));
});

test("a long standard answer stays visible after the first AI greeting", async (t) => {
  const { promise, resolve } = Promise.withResolvers();
  const response = summaryEndpoint(1);
  const dispute = "GET /api/v1/disputes/by-response/response-1";
  mockApi({
    ...sessionRoutes(),
    ...response,
    [dispute]: () => promise,
    "GET /api/v1/sessions/review-session/next-question-poll": question(1, "练习题"),
    "POST /api/v1/sessions/review-session/answer": grading(1, null, false),
  });

  const user = renderSession("/learn?plan_id=review-plan&auto_start=1");
  await clickReady(user, "不知道");
  await screen.findByText("标准答案");
  const originalHeight = Object.getOwnPropertyDescriptor(Element.prototype, "scrollHeight").get;
  t.mock.getter(Element.prototype, "scrollHeight", function () {
    return this.matches(".result-chat") ? 700 : originalHeight.call(this);
  });
  resolve(response[dispute]);
  const greeting = await screen.findByText("可以继续问我。");
  assert.equal(greeting.closest(".result-chat").scrollTop, 0);
});
