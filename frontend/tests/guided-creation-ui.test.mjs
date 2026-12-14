import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter, Route, Routes, useSearchParams } from "react-router-dom";
import { mockApi, render, screen, userEvent, waitFor, within } from "./helpers/browser.mjs";

const { default: CreateOutlineGuided } = await import("../src/pages/CreateOutlineGuided.tsx");
const { default: CreateOutlineDone } = await import("../src/pages/CreateOutlineDone.tsx");
const { useGuidedOutlineStore } = await import("../src/stores/guidedOutline.ts");
const { useAuthStore } = await import("../src/stores/auth.ts");
const { readCurrentGoal } = await import("../src/utils/currentGoal.ts");

const start = "POST /api/v1/outlines/guided/start";
const path = "/api/v1/outlines/guided/photography-draft";
const materials = "/api/v1/chat-attachments/guided/photography-draft";
const draft = {
  id: "photography-draft",
  status: "active",
  stage: "topic",
  revision: 1,
  domain: null,
  depth_type: null,
  depth_options_status: "none",
  generation_status: "idle",
  daily_minutes: null,
  initial_question_count: null,
  files: [],
  chapters: [],
  preferences: { style_tags: [], style_note: null, general_notes: [] },
  preferences_acknowledged: false,
};
const introduction = {
  id: "introduction",
  role: "ai",
  seq: 1,
  content: "你想学习什么？",
  meta: null,
  created_at: "2026-11-01T00:00:00Z",
};
const topic = { draft, messages: [introduction] };

function draftRoutes(initial = topic) {
  return {
    [start]: initial,
    [`GET ${path}`]: initial,
    [`GET ${path}/agent-activity`]: { activity: null },
    [`GET ${materials}/files`]: [],
    [`GET ${materials}/materials`]: {
      id: "workspace",
      revision: 1,
      mode: "topic",
      materials: [],
      dirty: false,
    },
  };
}

function LearningDestination() {
  const [params] = useSearchParams();
  return h("h1", null, `开始方案 ${params.get("plan_id")} (${params.get("auto_start")})`);
}

function renderCreation(topic) {
  render(
    h(
      MemoryRouter,
      { initialEntries: [{ pathname: "/outlines/new/guided", state: { topic } }] },
      h(
        Routes,
        null,
        h(Route, { path: "/outlines/new/guided", element: h(CreateOutlineGuided) }),
        h(Route, { path: "/outlines/new/done", element: h(CreateOutlineDone) }),
        h(Route, { path: "/learn", element: h(LearningDestination) }),
        h(Route, { path: "/", element: h("h1", null, "学习首页") }),
      ),
    ),
  );
  return userEvent.setup();
}

afterEach(() => {
  useGuidedOutlineStore.getState().reset();
  useAuthStore.setState(useAuthStore.getInitialState());
});

test("guided creation can recover a failed startup and reopen the draft", async () => {
  let attempts = 0;
  mockApi({
    ...draftRoutes(),
    [start]: () =>
      ++attempts === 1 ? Response.json({ detail: "服务不可用" }, { status: 503 }) : topic,
  });
  const user = renderCreation();
  await user.click(await screen.findByRole("button", { name: "重新加载" }));
  assert.ok(await screen.findByText(introduction.content));
  assert.equal(attempts, 2);
  await user.click(screen.getByRole("button", { name: "返回" }));
  assert.ok(screen.getByRole("heading", { name: "学习首页" }));
  assert.equal(useGuidedOutlineStore.getState().draft, null);
});

test("failed planning message is retried with the same request identifier and is shown only once", async () => {
  const attempts = [];
  mockApi({
    ...draftRoutes(),
    [`POST ${path}/chat`]: async (request) => {
      const body = await request.json();
      attempts.push(body);
      if (attempts.length === 1) return Response.json({ detail: "规划暂不可用" }, { status: 503 });
      return {
        draft: { ...draft, domain: "摄影", revision: 2 },
        messages: [
          introduction,
          { ...introduction, id: "topic", seq: 2, role: "user", content: body.message },
          { ...introduction, id: "response", seq: 3, content: "可以从曝光三要素开始。" },
        ],
      };
    },
  });
  const user = renderCreation("摄影");
  const input = await screen.findByRole("textbox");
  assert.equal(input.value, "我想学习摄影");
  await user.click(screen.getByRole("button", { name: "发送" }));
  await user.click(await screen.findByRole("button", { name: "重试这条消息" }));
  assert.ok(await screen.findByText("可以从曝光三要素开始。"));
  assert.equal(screen.getAllByText("我想学习摄影").length, 1);
  assert.equal(attempts.length, 2);
  assert.ok(attempts[0].request_id);
  assert.deepEqual(attempts[0], attempts[1]);
});

test("ready goals commit once and start the returned learning plan", async () => {
  useAuthStore.getState().login("learner", "refresh", { id: "learner" });
  const ready = {
    ...draft,
    stage: "confirm",
    domain: "摄影入门",
    depth_type: "basic",
    generation_status: "completed",
    daily_minutes: 15,
    initial_question_count: 3,
    chapters: [
      {
        index: 0,
        title: "曝光基础",
        description: "",
        kp_status: "completed",
        knowledge_points: [
          { id: "kp", title: "光圈", description: "", order_index: 0, user_note: null },
        ],
      },
    ],
  };
  let commits = 0;
  mockApi({
    ...draftRoutes({
      draft: ready,
      messages: [{ ...introduction, content: "学习方案已准备好。", meta: { card: "confirm" } }],
    }),
    [`POST ${path}/commit`]: () => {
      commits++;
      return {
        outline: {
          id: "photography",
          domain: ready.domain,
          knowledge_points: ready.chapters[0].knowledge_points,
        },
        plan: { id: "photography-plan", daily_minutes: 15, initial_question_count: 3 },
      };
    },
  });
  const user = renderCreation();
  const inspect = await screen.findByRole("button", { name: "查看并创建" });
  await waitFor(() => assert.equal(inspect.disabled, false));
  await user.click(inspect);
  const confirm = within(screen.getByRole("dialog", { name: "确认创建" }));
  const create = confirm.getByRole("button", { name: "创建目标", exact: true });
  await waitFor(() => assert.equal(create.disabled, false));
  await user.dblClick(create);
  assert.ok(await screen.findByRole("heading", { name: "创建成功" }));
  assert.ok(screen.getByText("首次安排 3 题"));
  assert.equal(readCurrentGoal("learner"), "photography");
  assert.equal(commits, 1);
  await user.click(screen.getByRole("button", { name: /开始学习/ }));
  assert.ok(screen.getByRole("heading", { name: "开始方案 photography-plan (1)" }));
  assert.equal(useGuidedOutlineStore.getState().commitResult, null);
});

const editPath = "/api/v1/outlines/photography/knowledge-points/edit";
const editMaterials = "/api/v1/chat-attachments/edit/photography";
const editIntro = { ...introduction, content: "你想怎样调整摄影目标？" };
const editBundle = {
  outline_id: "photography",
  domain: "摄影",
  base_revision: 8,
  outline_revision: 8,
  revision: 3,
  conversation: {
    draft: { ...draft, id: "photography", domain: "摄影", daily_minutes: 10, revision: 3 },
    messages: [editIntro],
  },
  chat_pending: false,
  turn: null,
  chapters: [],
  history: [],
  messages: [],
  changes: { added: [], removed: [], restored: [], modified: [] },
  cancelled_reservations: [],
  removed_kps: [],
};

function editRoutes(readEdit = () => editBundle) {
  return {
    [`GET ${editPath}`]: readEdit,
    [`GET ${editPath}/agent-activity`]: { activity: null },
    [`GET ${editMaterials}/files`]: [],
    [`GET ${editMaterials}/materials`]: {
      id: "edit-workspace",
      revision: 1,
      mode: "topic",
      materials: [],
      dirty: false,
    },
  };
}

function renderEditing() {
  useAuthStore.getState().login("learner", "refresh", { id: "learner" });
  render(
    h(
      MemoryRouter,
      { initialEntries: ["/outlines/photography/knowledge-points"] },
      h(
        Routes,
        null,
        h(Route, { path: "/outlines/:id/knowledge-points", element: h(CreateOutlineGuided) }),
        h(Route, { path: "/learn", element: h(LearningDestination) }),
        h(Route, { path: "/", element: h("h1", null, "学习首页") }),
      ),
    ),
  );
  return userEvent.setup();
}

test("goal editor can reload a failed conversation then safely retry the original message", async () => {
  let reads = 0;
  const asks = [];
  const message = "增加光圈练习";
  mockApi({
    ...editRoutes(() => {
      if (++reads === 1) return Response.json({ detail: "暂时无法载入调整记录" }, { status: 503 });
      return editBundle;
    }),
    [`POST ${editPath}/chat`]: async (request) => {
      asks.push(await request.json());
      if (asks.length === 1) return Response.json({ detail: "暂时无法完成调整" }, { status: 503 });
      return {
        ...editBundle,
        revision: 4,
        conversation: {
          ...editBundle.conversation,
          messages: [
            editIntro,
            { ...editIntro, id: "local-turn", seq: 2, role: "user", content: message },
            { ...editIntro, id: "server-answer", seq: 3, content: "已补充光圈选择练习。" },
          ],
        },
      };
    },
  });
  const user = renderEditing();
  await user.click(await screen.findByRole("button", { name: "重新加载" }));
  assert.ok(await screen.findByText(editIntro.content));
  await user.type(screen.getByRole("textbox"), message);
  await user.click(screen.getByRole("button", { name: "发送" }));
  const retry = await screen.findByRole("button", { name: /重新加载|重试这条消息/ });
  await waitFor(() => assert.equal(retry.disabled, false));
  assert.match(screen.getByRole("alert").textContent, /AI 服务暂时不可用/);
  await user.click(retry);
  assert.ok(await screen.findByText("已补充光圈选择练习。"));
  assert.equal(asks.length, 2);
  assert.deepEqual(asks[0], asks[1]);
  assert.match(asks[1].request_id, /^[a-f0-9-]{36}$/i);
  assert.equal(screen.getAllByText(message).length, 1);
  await user.click(screen.getByRole("button", { name: "返回" }));
  assert.ok(screen.getByRole("heading", { name: "学习首页" }));
});

test("a known failed revision retries the saved server message rather than creating a new post", async () => {
  let retries = 0;
  const failedTurn = {
    ...editBundle,
    turn: { status: "failed", message_id: "existing-message" },
  };
  mockApi({
    ...editRoutes(() => failedTurn),
    [`POST ${editPath}/retry-chat`]: async (request) => {
      retries++;
      assert.deepEqual(await request.json(), { message_id: "existing-message" });
      return {
        ...editBundle,
        conversation: {
          ...editBundle.conversation,
          messages: [{ ...editIntro, content: "上次调整已重试完成。" }],
        },
      };
    },
  });
  const user = renderEditing();
  assert.ok(await screen.findByText(/这次处理未完成，你的消息已保留/));
  await user.click(screen.getByRole("button", { name: "重试这条消息" }));
  assert.ok(await screen.findByText("上次调整已重试完成。"));
  assert.equal(retries, 1);
});

const readyEdit = {
  ...editBundle,
  changes: { ...editBundle.changes, added: ["光圈基础"] },
  conversation: {
    draft: { ...editBundle.conversation.draft, generation_status: "completed" },
    messages: [{ ...editIntro, content: "调整方案待确认。", meta: { card: "confirm" } }],
  },
};

test("an outstanding study queue keeps the edit change staged and links to the original plan", async () => {
  let commits = 0;
  mockApi({
    ...editRoutes(() => readyEdit),
    "GET /api/v1/plans/outline/photography": { id: "plan-photography", status: "active" },
    "GET /api/v1/plans/plan-photography/daily-queue": { total: 2 },
    [`POST ${editPath}/commit`]: () => {
      commits++;
      return readyEdit;
    },
  });
  const user = renderEditing();
  await user.click(await screen.findByRole("button", { name: "查看修改" }));
  const apply = await screen.findByRole("button", { name: "应用修改" });
  await waitFor(() => assert.equal(apply.disabled, false));
  await user.click(apply);
  assert.ok(await screen.findByText(/请先完成今日学习，再应用修改/));
  assert.equal(commits, 0);
  await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "返回" }));
  await user.click(screen.getByRole("button", { name: "去完成学习" }));
  assert.ok(screen.getByRole("heading", { name: "开始方案 plan-photography (1)" }));
});

test("chapter cards preserve other content while retrying a failed chapter and editing its requirements", async () => {
  const chapter = {
    index: 0,
    title: "逆光拍摄",
    description: "识别主体轮廓",
    kp_status: "failed",
    knowledge_points: [],
  };
  const untouched = {
    ...chapter,
    index: 1,
    title: "日常曝光",
    kp_status: "completed",
    knowledge_points: [{ id: "exposure", title: "测光模式", user_note: null }],
  };
  const revisedPoint = { id: "backlight", title: "轮廓光", user_note: null };
  const outlineMessage = {
    ...introduction,
    content: "可以按这两个章节学习。",
    meta: { card: "outline" },
  };
  let bundle = {
    draft: {
      ...draft,
      domain: "逆光拍摄入门",
      generation_status: "failed",
      chapters: [chapter, untouched],
    },
    messages: [outlineMessage],
  };
  let noteAttempts = 0;
  let retries = 0;
  mockApi({
    ...draftRoutes(bundle),
    [`GET ${path}`]: () => bundle,
    [`POST ${path}/retry-generation`]: async (request) => {
      retries++;
      assert.deepEqual(await request.json(), { chapter_index: 0 });
      bundle = {
        ...bundle,
        draft: {
          ...bundle.draft,
          generation_status: "completed",
          revision: 2,
          chapters: [
            { ...chapter, kp_status: "completed", knowledge_points: [revisedPoint] },
            untouched,
          ],
        },
      };
      return bundle;
    },
    [`POST ${path}/kp-note`]: async (request) => {
      noteAttempts++;
      const body = await request.json();
      assert.deepEqual(body, { kp_id: revisedPoint.id, user_note: "补充逆光人像例子" });
      if (noteAttempts === 1) return Response.json({ detail: "要求暂未保存" }, { status: 409 });
      bundle = {
        ...bundle,
        draft: {
          ...bundle.draft,
          revision: 3,
          chapters: [
            {
              ...bundle.draft.chapters[0],
              knowledge_points: [{ ...revisedPoint, user_note: body.user_note }],
            },
            untouched,
          ],
        },
      };
      return bundle;
    },
  });
  const user = renderCreation();
  const first = await screen.findByRole("button", { name: /逆光拍摄.*失败/ });
  assert.ok(screen.getByRole("button", { name: "重新生成本章" }));
  await user.click(first);
  assert.ok(screen.getByText("这一章暂未生成成功，其他章节已保留。"));
  await user.click(screen.getByRole("button", { name: "重试" }));
  assert.ok(await screen.findByText(revisedPoint.title));
  assert.equal(retries, 1);
  assert.ok(screen.getByRole("button", { name: /日常曝光.*1 个知识点/ }));
  await user.click(screen.getByRole("button", { name: "写下对这个知识点的期望" }));
  const note = screen.getByPlaceholderText(/你的期望/);
  await user.type(note, "补充逆光人像例子");
  await user.click(screen.getByRole("button", { name: "保存要求" }));
  assert.match((await screen.findByRole("alert")).textContent, /输入已保留/);
  assert.equal(note.value, "补充逆光人像例子");
  await user.click(screen.getByRole("button", { name: "保存要求" }));
  assert.ok(await screen.findByText("补充逆光人像例子"));
  assert.equal(noteAttempts, 2);
  await user.click(screen.getByRole("button", { name: "修改对这个知识点的期望" }));
  await user.clear(screen.getByPlaceholderText(/你的期望/));
  await user.click(screen.getByRole("button", { name: "取消" }));
  assert.ok(screen.getByText("补充逆光人像例子"));
  assert.equal(noteAttempts, 2);
});
