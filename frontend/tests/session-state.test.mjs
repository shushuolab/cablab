import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { mockApi, waitFor } from "./helpers/browser.mjs";

const { useSessionStore } = await import("../src/stores/session.ts");
const { getSessionCards, observeQuestion } = await import("../src/services/session.ts");
const { saveQuestionDraft } = await import("../src/utils/questionAnswers.ts");

const base = "/api/v1/sessions/timed-review";
const session = {
  id: "timed-review",
  user_id: "learner",
  plan_id: "review",
  type: "normal",
  status: "in_progress",
  current_index: 0,
  total_questions: 2,
  completed_count: 0,
};
const question = {
  question_id: "initial-question",
  kp_id: "initial-kp",
  question_index: 1,
  type: "sequence",
  content: {
    items: [
      { id: "one", text: "先尝试提取" },
      { id: "two", text: "再对照答案" },
    ],
  },
};
const nextQuestion = {
  ...question,
  question_id: "next-question",
  kp_id: "next-kp",
  question_index: 2,
};
const state = useSessionStore.getState;
const routes = {
  "POST /api/v1/sessions": session,
  [`GET ${base}/cards`]: { session, cards: [] },
  [`GET ${base}/next-question-poll`]: question,
};
const failure = (detail) => Response.json({ detail }, { status: 409 });

afterEach(() => {
  state().reset();
});

test("resuming shares an in-flight card snapshot and ignores it when the user exits before it arrives", async () => {
  let respond;
  const response = new Promise((resolve) => (respond = resolve));
  let reads = 0;
  mockApi({
    [`GET ${base}/cards`]: () => {
      reads++;
      return response;
    },
  });
  const resume = state().resumeSessionAndLoadQuestion(session.id);
  const snapshot = getSessionCards(session.id);
  await waitFor(() => assert.equal(reads, 1));
  state().reset();
  respond({ session, cards: [{ index: 0, question, grading: null }] });
  await resume;
  assert.equal((await snapshot).session.id, session.id);
  assert.deepEqual(state().step, { type: "idle" });
  assert.deepEqual(state().cards, []);
  assert.equal(state().loading, false);
});

test("a pending question shows the topic, polls once, and stops polling on reset", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let polls = 0;
  mockApi({
    ...routes,
    [`GET ${base}/next-question-poll`]: () => {
      polls++;
      return polls === 2 ? question : { status: "pending", kp_title: "复习安排" };
    },
  });
  await state().startSessionAndLoadQuestion(session.plan_id);
  assert.equal(state().step.type, "loading_question");
  assert.equal(state().step.kpTitle, "复习安排");
  assert.equal(state().loading, true);
  t.mock.timers.tick(2000);
  for (let attempt = 0; attempt < 20 && state().step.type !== "answering"; attempt++) {
    await new Promise((resolve) => setImmediate(resolve));
  }
  assert.equal(state().step.type, "answering");
  assert.equal(state().step.question.question_id, question.question_id);
  assert.equal(polls, 2);
  state().reset();
  await state().startSessionAndLoadQuestion(session.plan_id);
  assert.equal(state().step.type, "loading_question");
  state().reset();
  t.mock.timers.tick(5000);
  assert.equal(polls, 3);
});

test("regeneration keeps the old draft on failure and retries with the same request ID", async () => {
  const replaced = { ...question, question_id: "regenerated-question" };
  const attempts = [];
  mockApi({
    ...routes,
    [`POST ${base}/regenerate-question`]: async (request) => {
      attempts.push(await request.json());
      return attempts.length === 1 ? failure("生成暂未完成") : replaced;
    },
  });
  await state().startSessionAndLoadQuestion(session.plan_id);
  saveQuestionDraft(session.user_id, session.id, question.question_id, ["one"]);
  const key = `question_draft:${session.user_id}:${session.id}:${question.question_id}`;
  await state().refreshQuestion();
  assert.equal(state().step.type, "answering");
  assert.equal(state().step.question.question_id, question.question_id);
  assert.equal(localStorage.getItem(key), '["one"]');
  assert.equal(state().error, "生成暂未完成");
  await state().refreshQuestion();
  assert.equal(state().step.question.question_id, replaced.question_id);
  assert.equal(state().cards[0].question.question_id, replaced.question_id);
  assert.equal(localStorage.getItem(key), null);
  assert.equal(state().error, null);
  assert.equal(attempts.length, 2);
  assert.deepEqual(attempts[0], attempts[1]);
  assert.equal(attempts[1].question_id, question.question_id);
  assert.ok(attempts[1].request_id);
});

test("navigation waits for assisted observations, retains context on failure, and reviews graded cards offline", async () => {
  let releaseObservation;
  const observation = new Promise((resolve) => (releaseObservation = resolve));
  const calls = [];
  const grading = { response_id: "response-2", is_correct: true, user_answer: ["one", "two"] };
  mockApi({
    ...routes,
    [`GET ${base}/cards`]: {
      session,
      cards: [{ index: 1, question: nextQuestion, grading, collapsed: false }],
    },
    [`POST ${base}/question-observation`]: async (request) => {
      const data = await request.json();
      calls.push(["observation", data]);
      if (calls.length === 1) await observation;
      return { assisted: true };
    },
    [`POST ${base}/navigate`]: async (request) => {
      calls.push(["navigate", await request.json()]);
      return failure("切换尚未完成");
    },
  });
  await state().resumeSessionAndLoadQuestion(session.id);
  await state().navigateCard(-1);
  await state().navigateCard(2);
  assert.deepEqual(calls, []);
  await state().navigateCard(1);
  assert.equal(state().step.type, "result");
  assert.equal(state().step.revisiting, true);
  assert.equal(state().cards.find((card) => card.index === 1).collapsed, true);
  assert.deepEqual(calls, []);
  const initial = observeQuestion(session.id, question.question_id, true);
  await waitFor(() => assert.equal(calls.length, 1));
  const activating = state().navigateCard(0);
  assert.equal(state().loading, true);
  assert.equal(calls.length, 1);
  await state().submitAnswer(["one", "two"]);
  releaseObservation();
  await initial;
  await activating;
  assert.deepEqual(calls, [
    ["observation", { question_id: question.question_id, assisted: true }],
    ["observation", { question_id: question.question_id, assisted: true }],
    ["navigate", { index: 0 }],
  ]);
  assert.equal(state().step.type, "overview");
  assert.equal(state().step.session.id, session.id);
  assert.equal(state().error, "切换尚未完成");
});

test("giving up sends no answer, retains local work on failure and resets the correct streak", async () => {
  const attempts = [];
  mockApi({
    ...routes,
    [`POST ${base}/question-observation`]: { assisted: false },
    [`POST ${base}/answer`]: async (request) => {
      const answer = await request.json();
      attempts.push(answer);
      return attempts.length === 1
        ? failure("判分暂不可用")
        : { current_index: 1, total_questions: 2, session_completed: false };
    },
  });
  await state().startSession(session.plan_id);
  await state().loadQuestion();
  useSessionStore.setState({ streak: 2 });
  saveQuestionDraft(session.user_id, session.id, question.question_id, ["one"]);
  await state().giveUp();
  assert.equal(state().step.type, "answering");
  assert.equal(state().streak, 2);
  assert.equal(state().error, "判分暂不可用");
  await state().giveUp();
  assert.equal(state().step.type, "result");
  assert.equal(state().step.session.completed_count, 1);
  assert.equal(state().step.userAnswer, null);
  assert.equal(state().streak, 0);
  assert.ok(attempts.every(({ is_give_up, user_answer }) => is_give_up && user_answer === null));
  assert.equal(attempts.length, 2);
  assert.equal(
    localStorage.getItem(`question_draft:${session.user_id}:${session.id}:${question.question_id}`),
    null,
  );
});
