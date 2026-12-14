import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { mockApi, waitFor } from "./helpers/browser.mjs";

const { useGuidedOutlineStore } = await import("../src/stores/guidedOutline.ts");
const { useToastStore } = await import("../src/stores/toast.ts");

const path = "/api/v1/outlines/guided";
const draftPath = `${path}/draft-photography`;
const initial = {
  draft: {
    id: "draft-photography",
    status: "active",
    generation_status: "idle",
    depth_options_status: "ready",
    revision: 4,
    daily_minutes: 10,
  },
  messages: [{ id: "welcome", role: "ai", content: "请选择学习深度" }],
};
const flow = useGuidedOutlineStore.getState;
const withDraft = (values) => ({ ...initial, draft: { ...initial.draft, ...values } });

afterEach(() => {
  flow().reset();
  useToastStore.setState(useToastStore.getInitialState());
});

test("the service persists settings in order and applies the complete server snapshots", async () => {
  let releaseMinutes;
  const minutesSaved = new Promise((resolve) => (releaseMinutes = resolve));
  const events = [];
  const preferences = { style_tags: ["例题"], style_note: "摄影练习", general_notes: [] };
  mockApi({
    [`POST ${path}/start`]: initial,
    [`POST ${draftPath}/minutes`]: async (request, url) => {
      events.push("minutes");
      assert.deepEqual(await request.json(), { daily_minutes: 20 });
      assert.equal(url.searchParams.get("silent"), "true");
      await minutesSaved;
      return withDraft({ daily_minutes: 20, revision: 5 });
    },
    [`POST ${draftPath}/preferences`]: async (request, url) => {
      events.push("preferences");
      assert.deepEqual(await request.json(), preferences);
      assert.equal(url.searchParams.get("silent"), "true");
      return withDraft({ daily_minutes: 20, preferences, revision: 6 });
    },
    [`POST ${draftPath}/learning-mode`]: async (request) => {
      events.push("learning-mode");
      assert.deepEqual(await request.json(), { learning_mode: "knowledge_first" });
      return withDraft({
        daily_minutes: 20,
        preferences,
        learning_mode: "knowledge_first",
        revision: 7,
      });
    },
  });
  assert.deepEqual(await flow().startOrResume(), { ok: true });
  const minutes = flow().pickMinutes(20, true);
  const prefs = flow().savePreferences(preferences);
  const mode = flow().saveLearningMode("knowledge_first");
  await waitFor(() => assert.deepEqual(events, ["minutes"]));
  assert.equal(flow().draft.daily_minutes, 10);
  releaseMinutes();
  assert.deepEqual(await Promise.all([minutes, prefs, mode]), [true, true, true]);
  assert.deepEqual(events, ["minutes", "preferences", "learning-mode"]);
  assert.deepEqual(flow().draft, {
    ...initial.draft,
    daily_minutes: 20,
    preferences,
    learning_mode: "knowledge_first",
    revision: 7,
  });
  assert.equal(flow().actionPending, null);
});

test("the depth action starts generation and a failed chapter can be retried without restarting the goal", async () => {
  const writes = [];
  mockApi({
    [`POST ${path}/start`]: initial,
    [`POST ${draftPath}/depth`]: async (request) => {
      writes.push(await request.json());
      return withDraft({ generation_status: "awaiting_confirmation", revision: 5 });
    },
    [`POST ${draftPath}/generate-points`]: async (request) => {
      writes.push(await request.json());
      return withDraft({ generation_status: "generating", revision: 6 });
    },
    [`GET ${draftPath}`]: () => withDraft({ generation_status: "failed", revision: 7 }),
    [`POST ${draftPath}/retry-generation`]: async (request) => {
      writes.push(await request.json());
      return withDraft({ generation_status: "completed", revision: 8 });
    },
    [`POST ${draftPath}/kp-note`]: async (request) => {
      writes.push(await request.json());
      return Response.json({ detail: "请稍后编辑要求" }, { status: 409 });
    },
    [`POST ${draftPath}/initial-question-count`]: async (request) => {
      writes.push(await request.json());
      return withDraft({ generation_status: "completed", initial_question_count: 6, revision: 9 });
    },
  });
  await flow().startOrResume();
  await flow().pickDepth("basic");
  await flow().retryGeneration();
  assert.equal(flow().draft.generation_status, "generating");
  assert.ok(flow().pollTimer);
  await waitFor(() => assert.equal(flow().draft.generation_status, "failed"), { timeout: 4000 });
  assert.equal(flow().pollTimer, null);
  await flow().retryGeneration(2);
  assert.equal(flow().draft.generation_status, "completed");
  await assert.rejects(flow().saveKpNote("kp-aperture", "请补充例题"), /输入已保留/);
  assert.equal(useToastStore.getState().message, "请稍后编辑要求");
  await flow().pickQuestionCount(6);
  assert.equal(flow().draft.initial_question_count, 6);
  assert.deepEqual(writes, [
    { depth_type: "basic" },
    { revision: 5 },
    { chapter_index: 2 },
    { kp_id: "kp-aperture", user_note: "请补充例题" },
    { count: 6 },
  ]);
});

test("leaving the guided flow discards a slow reply without switching drafts", async () => {
  let finish;
  const delayed = new Promise((resolve) => (finish = resolve));
  let posts = 0;
  mockApi({
    [`POST ${path}/start`]: initial,
    [`POST ${draftPath}/chat`]: async (request) => {
      posts++;
      assert.equal((await request.json()).message, "摄影入门");
      return delayed;
    },
  });
  await flow().startOrResume();
  const sending = flow().sendChat("摄影入门");
  await waitFor(() => assert.equal(posts, 1));
  await flow().sendChat("这条不应重复提交");
  assert.equal(posts, 1);
  flow().reset();
  finish(withDraft({ domain: "摄影入门", revision: 5 }));
  await sending;
  assert.equal(flow().draft, null);
  assert.deepEqual(flow().messages, []);
  assert.equal(flow().chatSending, false);
});
