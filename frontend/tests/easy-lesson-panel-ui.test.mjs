import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter, Route, Routes, useParams } from "react-router-dom";
import "fake-indexeddb/auto";
import { act, mockApi, render, screen, userEvent, waitFor, within } from "./helpers/browser.mjs";

const { default: LessonPanelPage } = await import("../src/pages/LessonPanelPage.tsx");
const { LESSON_COMPLETED_EVENT } = await import("../src/services/easyLesson.ts");
const { useMascotStore } = await import("../src/stores/mascot.ts");
const statusEndpoint = "GET /api/v1/easy-lessons/status";
const readyLesson = {
  lesson_id: "lesson-1",
  kp_id: "aperture",
  kp_title: "光圈",
  kp_titles: ["光圈", "景深"],
  listened: false,
};
const status = {
  status: "idle",
  preparing_lesson_id: null,
  preparing_sections_finalized: 0,
  today_ready_lessons: [],
  reservations: [],
};

function routes(extra) {
  return {
    [statusEndpoint]: status,
    "GET /api/v1/lesson-reservations": { reservations: [] },
    "GET /api/v1/easy-lessons/library": { items: [], total: 0 },
    "GET /api/v1/outlines": { outlines: [] },
    ...extra,
  };
}

function PlayerDestination() {
  return h("h1", null, `播放器 ${useParams().lessonId}`);
}

function renderPanel() {
  render(
    h(
      MemoryRouter,
      { initialEntries: ["/scenes/lessons"] },
      h(
        Routes,
        null,
        h(Route, { path: "/scenes/lessons", element: h(LessonPanelPage) }),
        h(Route, { path: "/scenes/lesson/:lessonId", element: h(PlayerDestination) }),
        h(Route, { path: "/outlines/new", element: h("h1", null, "目标创建流程") }),
      ),
    ),
  );
  return userEvent.setup();
}

test("lesson center recovers a status request failure and links users without targets to creation", async () => {
  let statusCalls = 0;
  mockApi(
    routes({
      [statusEndpoint]: () =>
        ++statusCalls === 1 ? Response.json({ detail: "状态暂不可用" }, { status: 503 }) : status,
    }),
  );
  const user = renderPanel();
  assert.ok(await screen.findByText("课堂加载失败"));
  await user.click(screen.getByRole("button", { name: "重新加载" }));
  assert.ok(await screen.findByRole("heading", { name: "先创建学习目标" }));
  await user.click(screen.getByRole("button", { name: "创建学习目标" }));
  assert.ok(screen.getByRole("heading", { name: "目标创建流程" }));
  assert.equal(statusCalls, 2);
});

test("classroom entries deduplicate completed reservations and open the correct lesson", async () => {
  mockApi(
    routes({
      [statusEndpoint]: {
        ...status,
        status: "ready",
        today_ready_lessons: [readyLesson],
        reservations: [
          {
            ...readyLesson,
            id: "reservation-1",
            status: "ready",
            scheduled_at: "2037-02-01T09:00:00Z",
          },
        ],
      },
    }),
  );
  const user = renderPanel();
  const available = within(await screen.findByRole("region", { name: "可收听的课堂" }));
  assert.equal(available.getAllByText("光圈、景深").length, 1);
  await user.click(available.getByRole("button", { name: /播放课堂/ }));
  assert.ok(await screen.findByRole("heading", { name: "播放器 lesson-1" }));
});

test("while switching goals, lesson generation waits for the newly selected knowledge points", async () => {
  const first = {
    id: "foreign-language",
    domain: "日语",
    status: "active",
    kp_stats: { total: 1 },
  };
  const second = { id: "photography", domain: "摄影", status: "active", kp_stats: { total: 1 } };
  let finish;
  const pending = new Promise((resolve) => {
    finish = resolve;
  });
  let secondRequested = false;
  mockApi(
    routes({
      "GET /api/v1/outlines": { outlines: [first, second] },
      "GET /api/v1/outlines/foreign-language": {
        ...first,
        knowledge_points: [{ id: "kp-1", title: "问候语" }],
      },
      "GET /api/v1/outlines/photography": async () => {
        secondRequested = true;
        await pending;
        return { ...second, knowledge_points: [{ id: "kp-2", title: "光圈" }] };
      },
    }),
  );
  const user = renderPanel();
  const target = await screen.findByRole("button", { name: "新课堂的学习目标：日语" });
  assert.equal(screen.getByRole("button", { name: "即时生成" }).disabled, false);
  await user.click(target);
  const chooser = within(screen.getByRole("dialog", { name: "选择学习目标" }));
  assert.equal(chooser.getByRole("button", { name: /日语/ }).getAttribute("aria-pressed"), "true");
  await user.click(chooser.getByRole("button", { name: /摄影/ }));
  await waitFor(() => assert.equal(secondRequested, true));
  assert.equal(screen.getByRole("button", { name: "即时生成" }).disabled, true);
  await act(async () => finish());
  assert.ok(await screen.findByRole("button", { name: "新课堂的学习目标：摄影" }));
  assert.equal(screen.getByRole("button", { name: "即时生成" }).disabled, false);
});

const photography = {
  id: "photography",
  domain: "摄影",
  status: "active",
  kp_stats: { total: 1 },
  knowledge_points: [{ id: "aperture", title: "光圈", mastery_tag: "unknown" }],
};

const preparing = {
  ...status,
  status: "preparing",
  preparing_lesson_id: "photography-progress",
  preparing_progress: 23,
  preparing_sections_finalized: 1,
  preparing_total_sections: 4,
  preparing_message: "正在检查剩余文稿",
};

async function clickReady(user, name, scope = screen) {
  const button = await scope.findByRole("button", { name });
  await waitFor(() => assert.equal(button.disabled, false));
  await user.click(button);
}

test("realtime generation opens listen-while-preparing once the first segment is available", async () => {
  let current = status;
  const requests = [];
  mockApi(
    routes({
      [statusEndpoint]: () => current,
      "GET /api/v1/outlines": { outlines: [photography] },
      "GET /api/v1/outlines/photography": photography,
      "GET /api/v1/easy-lessons/photography-progress": { kp_title: "光圈基础" },
      "POST /api/v1/easy-lessons/prepare": async (request) => {
        const body = await request.json();
        requests.push(body);
        assert.ok(body.request_id);
        assert.deepEqual(body.kp_ids, ["aperture"]);
        assert.equal(body.outline_id, "photography");
        current = preparing;
        return { status: "preparing", lesson_id: preparing.preparing_lesson_id };
      },
    }),
  );
  const user = renderPanel();
  await clickReady(user, "即时生成");
  const content = within(await screen.findByRole("dialog", { name: "课堂内容" }));
  await clickReady(user, /光圈.*未学习/, content);
  await clickReady(user, "下一步", content);
  const realtime = within(await screen.findByRole("dialog", { name: "即时课堂" }));
  await clickReady(user, "开始准备课堂", realtime);
  const pending = within(await screen.findByRole("region", { name: "正在准备的课堂" }));
  assert.ok(await pending.findByRole("heading", { name: "光圈基础" }));
  assert.ok(pending.getByText("首节已备好"));
  assert.ok(pending.getByText("正在检查剩余文稿"));
  assert.equal(pending.getByRole("progressbar").getAttribute("aria-valuenow"), "23");
  assert.equal(screen.getByRole("button", { name: "即时课堂准备中" }).disabled, true);
  await clickReady(user, "开始收听", pending);
  assert.ok(await screen.findByRole("heading", { name: "播放器 photography-progress" }));
  assert.equal(requests.length, 1);
});

test("ready cards and preparation detail stay distinct when status and listening history refresh", async (t) => {
  globalThis.IntersectionObserver = class {
    observe() {}
    disconnect() {}
  };
  t.after(() => delete globalThis.IntersectionObserver);
  const reserved = { lesson_id: "recorded-portrait", kp_id: "portrait", kp_title: "人像特写" };
  const illustrated = {
    id: "diagram-reservation",
    kp_title: "长焦透视",
    lesson_id: "telephoto-preparation",
    audio_ready: true,
    scheduled_at: "2037-02-01T09:00:00Z",
    status: "generating",
    presentation_mode: "illustrated",
    duration_minutes: 10,
    visual_progress: "正在绘制最后一幕",
  };
  let current = {
    ...preparing,
    preparing_progress: 130,
    today_ready_lessons: [readyLesson],
    reservations: [{ ...reserved, id: "portrait-reservation", status: "ready" }, illustrated],
  };
  let library = {
    items: [
      {
        lesson_id: reserved.lesson_id,
        duration_seconds: 240,
        presentation_mode: "illustrated",
        visual_status: "failed",
      },
    ],
    total: 1,
  };
  mockApi(
    routes({
      [statusEndpoint]: () => current,
      "GET /api/v1/outlines": { outlines: [photography] },
      "GET /api/v1/outlines/photography": photography,
      "GET /api/v1/easy-lessons/photography-progress": { kp_title: "光圈基础" },
      "GET /api/v1/easy-lessons/library": () => library,
    }),
  );
  const user = renderPanel();
  assert.ok(await screen.findByText("2 堂可听 · 2 堂备课中"));
  const ready = within(screen.getByRole("region", { name: "可收听的课堂" }));
  assert.ok(await ready.findByText(/图解未完成/));
  assert.ok(ready.getByRole("button", { name: /播放课堂.*人像特写/ }));
  assert.ok(screen.getByRole("button", { name: /下次预约.*已预约 1 堂/ }));
  await clickReady(user, /2 堂课堂备课中/);
  const details = within(screen.getByRole("dialog", { name: "备课详情" }));
  assert.equal(details.getByRole("progressbar").getAttribute("aria-valuenow"), "100");
  assert.ok(details.getByText("正在绘制最后一幕"));
  assert.ok(details.queryByRole("button", { name: "开始收听" }) === null);
  assert.ok(details.queryByRole("button", { name: "停止图解" }) === null);
  current = { ...status, today_ready_lessons: [readyLesson, reserved] };
  library = {
    items: [{ ...library.items[0], listened_at: "2037-02-01T10:00:00Z" }],
    total: 1,
  };
  await act(async () => window.dispatchEvent(new CustomEvent(LESSON_COMPLETED_EVENT)));
  assert.ok(await details.findByText("备课已结束"));
  await clickReady(user, "返回课堂", details);
  await waitFor(() => {
    const updated = within(screen.getByRole("region", { name: "可收听的课堂" }));
    assert.ok(!updated.queryByRole("button", { name: /人像特写/ }));
    assert.ok(updated.getByText("光圈、景深"));
  });
});

test("illustrated cards fetch their private thumbnail only near the viewport and release it on navigation", async (t) => {
  const observations = new Map();
  globalThis.IntersectionObserver = class {
    constructor(callback, options) {
      this.callback = callback;
      assert.equal(options.rootMargin, "160px");
    }
    observe(node) {
      this.node = node;
      observations.set(node, this.callback);
    }
    disconnect() {
      observations.delete(this.node);
    }
  };
  t.after(() => delete globalThis.IntersectionObserver);

  const id = "10000000-0000-0000-0000-000000000006";
  const visualHost = `easy-lessons/${id}/visual`;
  const imagePath = `${visualHost}/assets/${"3".repeat(24)}`;
  let manifests = 0;
  let downloads = 0;
  const revoke = t.mock.method(URL, "revokeObjectURL");
  mockApi(
    routes({
      [statusEndpoint]: { ...status, today_ready_lessons: [{ ...readyLesson, lesson_id: id }] },
      "GET /api/v1/easy-lessons/library": {
        items: [{ lesson_id: id, presentation_mode: "illustrated", visual_status: "ready" }],
        total: 1,
      },
      [`GET /api/v1/${visualHost}`]: () => {
        manifests++;
        return { status: "ready", manifest: { scenes: [{ image_url: imagePath }] } };
      },
      [`GET /api/v1/${imagePath}`]: () => {
        downloads++;
        return new Response("png", { headers: { "Content-Type": "image/png" } });
      },
    }),
  );
  const user = renderPanel();
  const card = await screen.findByRole("button", { name: /播放课堂.*光圈、景深/ });
  await waitFor(() => assert.equal(observations.size, 1));
  const [thumbnail, notify] = [...observations.entries()][0];
  assert.ok(thumbnail.querySelector("img") === null);
  await act(async () => notify([{ target: thumbnail, isIntersecting: false }]));
  assert.equal(manifests, 0);
  await act(async () => notify([{ target: thumbnail, isIntersecting: true }]));
  await waitFor(() => assert.ok(thumbnail.querySelector("img")));
  const objectUrl = thumbnail.querySelector("img").src;
  assert.match(objectUrl, /^blob:/);
  assert.equal(manifests, 1);
  assert.equal(downloads, 1);
  assert.equal(observations.size, 0);
  await user.click(card);
  assert.ok(await screen.findByRole("heading", { name: `播放器 ${id}` }));
  assert.ok(revoke.mock.calls.some(({ arguments: args }) => args[0] === objectUrl));
});

test("a preparing classroom keeps its status and progress across the learner's companion choices", async (t) => {
  const previous = useMascotStore.getState().selected;
  t.after(() => useMascotStore.setState({ selected: previous }));
  mockApi(
    routes({
      [statusEndpoint]: {
        ...preparing,
        preparing_progress: 0,
        preparing_message: null,
        preparing_sections_finalized: 0,
        preparing_total_sections: undefined,
      },
      "GET /api/v1/easy-lessons/photography-progress": { kp_title: "光圈基础" },
    }),
  );
  renderPanel();
  const pending = await screen.findByRole("region", { name: "正在准备的课堂" });
  const progress = within(pending).getByRole("progressbar");
  assert.equal(progress.getAttribute("aria-valuenow"), "0");
  assert.ok(within(pending).getByText("正在整理讲解内容"));
  assert.ok(!within(pending).queryByRole("button", { name: "开始收听" }));
  for (const mascot of ["fold", "glyph", "hollow"]) {
    await act(async () => assert.equal(useMascotStore.getState().setSelected(mascot), true));
    assert.ok(pending.querySelector(`[data-mascot="${mascot}"] svg`));
    assert.equal(pending.querySelectorAll("[data-mascot]").length, 1);
    assert.equal(progress.getAttribute("aria-valuenow"), "0");
  }
});
