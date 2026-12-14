import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import "fake-indexeddb/auto";
import {
  act,
  fireEvent,
  mockApi,
  render,
  screen,
  userEvent,
  waitFor,
  within,
} from "./helpers/browser.mjs";

const { default: EasyLessonPlayer } = await import("../src/pages/EasyLessonPlayer.tsx");
const { default: LessonPlayerCapsule } = await import("../src/components/LessonPlayerCapsule.tsx");
const { useLessonPlayerStore } = await import("../src/stores/lessonPlayer.ts");
const { useToastStore } = await import("../src/stores/toast.ts");
const { dispatchBackInterceptors } = await import("../src/utils/backIntercept.ts");

const fixtureAudio = [];
globalThis.Audio = class extends window.EventTarget {
  constructor(url) {
    super();
    this.src = url;
    this.duration = 90;
    this.currentTime = 0;
    this.paused = true;
    this.ended = false;
    fixtureAudio.push(this);
    queueMicrotask(() => this.dispatchEvent(new Event("loadedmetadata")));
  }
  async play() {
    this.paused = false;
    this.dispatchEvent(new Event("playing"));
  }
  pause() {
    this.paused = true;
  }
  removeAttribute(name) {
    delete this[name];
  }
  load() {}
};
globalThis.ResizeObserver = class {
  observe() {}
  disconnect() {}
};
globalThis.innerWidth = window.innerWidth;
globalThis.innerHeight = window.innerHeight;
window.HTMLElement.prototype.scrollTo = function ({ top }) {
  this.scrollTop = top;
};
window.Range.prototype.getBoundingClientRect = () => new window.DOMRect();

const root = "/api/v1/easy-lessons/classroom-1";
const chatRoutes = {
  "GET /api/v1/chat-attachments/lesson/classroom-1/files": [],
  "GET /api/v1/chat-attachments/lesson/classroom-1/materials": { materials: [] },
};
const lesson = {
  id: "classroom-1",
  kp_id: "depth-of-field",
  kp_title: "景深基础",
  kp_titles: ["景深基础", "光圈"],
  outline_domain: "摄影",
  outline_id: "photography",
  status: "ready",
  presentation_mode: "audio",
  script_text: "第一段说明会同步出现。",
  duration_seconds: 90,
  lesson_date: "2026-11-01",
  sections_finalized: 1,
  total_sections: 1,
  audio_size_bytes: 8,
};

function LibraryDestination() {
  const navigate = useNavigate();
  return h(
    "main",
    null,
    h("h1", null, "课堂列表"),
    h("button", { onClick: () => navigate("/scenes/lesson/classroom-1") }, "返回播放器"),
  );
}

function PlayerRoute() {
  const { search } = useLocation();
  return h("main", { "data-route-search": search }, h(EasyLessonPlayer));
}

function renderPlayer(entry = "/scenes/lesson/classroom-1", { showCapsule = false } = {}) {
  render(
    h(
      MemoryRouter,
      { initialEntries: [entry] },
      h(
        Routes,
        null,
        h(Route, { path: "/scenes/lesson/:lessonId", element: h(PlayerRoute) }),
        h(Route, { path: "/scenes/lessons", element: h(LibraryDestination) }),
      ),
      showCapsule && h(LessonPlayerCapsule),
    ),
  );
  return userEvent.setup();
}

afterEach(() => {
  useLessonPlayerStore.getState().stop();
  useLessonPlayerStore.setState(useLessonPlayerStore.getInitialState());
  useToastStore.setState(useToastStore.getInitialState());
  fixtureAudio.length = 0;
  localStorage.clear();
});

test("playback keeps its audio and position across routes, with working pause, speed and seek", async () => {
  let downloads = 0;
  let plays = 0;
  mockApi({
    ...chatRoutes,
    [`GET ${root}`]: lesson,
    [`GET ${root}/audio`]: () => {
      downloads++;
      return new Response("testaudio", { headers: { "Content-Type": "audio/mpeg" } });
    },
    [`GET ${root}/timeline`]: (_request, url) => {
      assert.equal(url.searchParams.get("after_beat"), "0");
      return { version: 1, beats: [], total_beats: 0, is_complete: true };
    },
    [`POST ${root}/playback-started`]: () => {
      plays++;
      return new Response(null, { status: 204 });
    },
  });
  const user = renderPlayer();
  assert.ok(await screen.findByRole("heading", { name: "景深基础、光圈" }));
  const pause = await screen.findByRole("button", { name: "暂停" });
  assert.ok(screen.getByText("第一段说明会同步出现。"));
  assert.equal(downloads, 1);
  assert.equal(plays, 1);
  await user.click(pause);
  assert.ok(screen.getByText("已暂停"));
  await user.click(screen.getByRole("button", { name: "播放倍速，当前 1 倍" }));
  const rates = within(screen.getByRole("dialog", { name: "播放倍速" }));
  await user.click(rates.getByRole("button", { name: "1.5 倍速" }));
  assert.equal(fixtureAudio[0].playbackRate, 1.5);
  fireEvent.change(screen.getByRole("slider", { name: "播放进度" }), { target: { value: "30" } });
  assert.equal(fixtureAudio[0].currentTime, 30);
  await user.click(screen.getByRole("button", { name: "播放" }));
  await screen.findByRole("button", { name: "暂停" });
  await user.click(screen.getByRole("button", { name: "返回" }));
  assert.ok(screen.getByRole("heading", { name: "课堂列表" }));
  assert.equal(fixtureAudio[0].paused, false);
  await user.click(screen.getByRole("button", { name: "返回播放器" }));
  assert.ok(await screen.findByText("0:30"));
  assert.ok(screen.getByRole("button", { name: "暂停" }));
  assert.equal(fixtureAudio.length, 1);
  assert.equal(downloads, 1);
});

test("stopping before a lesson is ready confirms deletion and retries recoverable failures", async () => {
  let stops = 0;
  mockApi({
    ...chatRoutes,
    [`GET ${root}`]: { ...lesson, status: "stopping", audio_size_bytes: 0 },
    [`POST ${root}/stop`]: () =>
      ++stops === 1
        ? Response.json({ detail: "正在收尾，请稍后重试" }, { status: 409 })
        : { status: "deleted", reservation_ids: [], lesson_ids: [lesson.id] },
  });
  const user = renderPlayer();
  const stop = await screen.findByRole("button", { name: "停止备课" });
  await user.click(stop);
  await user.click(
    within(screen.getByRole("alertdialog")).getByRole("button", { name: "继续备课" }),
  );
  assert.equal(stops, 0);
  await user.click(stop);
  const dialog = within(screen.getByRole("alertdialog", { name: "停止备课？" }));
  await user.click(dialog.getByRole("button", { name: "停止并删除" }));
  await waitFor(() => assert.equal(useToastStore.getState().message, "正在收尾，请稍后重试"));
  assert.ok(screen.getByRole("alertdialog"));
  await user.dblClick(dialog.getByRole("button", { name: "停止并删除" }));
  assert.ok(await screen.findByRole("heading", { name: "课堂列表" }));
  assert.equal(stops, 2);
  assert.equal(useToastStore.getState().message, "备课已停止，课堂已删除");
  assert.equal(fixtureAudio.length, 0);
});

test("removed lesson redirects to the lesson list before starting audio", async (t) => {
  const log = t.mock.method(console, "error", () => {});
  mockApi({
    ...chatRoutes,
    [`GET ${root}`]: () => Response.json({ detail: "课堂已移除" }, { status: 404 }),
  });
  renderPlayer();
  assert.ok(await screen.findByRole("heading", { name: "课堂列表" }));
  assert.equal(useToastStore.getState().message, "课堂已移除");
  assert.equal(fixtureAudio.length, 0);
  assert.equal(log.mock.callCount(), 1);
});

function mockIllustrationBrowser(t) {
  const originalImage = Object.getOwnPropertyDescriptor(globalThis, "Image");
  const originalMatchMedia = Object.getOwnPropertyDescriptor(globalThis, "matchMedia");
  const originalScreen = Object.getOwnPropertyDescriptor(globalThis, "screen");
  Object.defineProperty(globalThis, "Image", {
    configurable: true,
    value: class {
      naturalWidth = 768;
      naturalHeight = 432;

      set src(url) {
        this.url = url;
        queueMicrotask(() => this.onload());
      }
    },
  });
  const motion = new window.EventTarget();
  motion.matches = false;
  const orientation = new window.EventTarget();
  orientation.matches = false;
  Object.defineProperty(globalThis, "matchMedia", {
    configurable: true,
    value: (media) => (media.includes("prefers-reduced-motion") ? motion : orientation),
  });
  Object.defineProperty(globalThis, "screen", {
    configurable: true,
    value: { orientation: { lock: t.mock.fn(async () => {}), unlock: t.mock.fn() } },
  });
  t.after(() => {
    Object.defineProperty(globalThis, "Image", originalImage);
    if (originalMatchMedia) Object.defineProperty(globalThis, "matchMedia", originalMatchMedia);
    else delete globalThis.matchMedia;
    if (originalScreen) Object.defineProperty(globalThis, "screen", originalScreen);
    else delete globalThis.screen;
  });

  const contexts = new Map();
  t.mock.method(window.HTMLCanvasElement.prototype, "getContext", function (kind) {
    assert.equal(kind, "2d");
    if (!contexts.has(this)) {
      const calls = [];
      const context = { calls };
      for (const name of [
        "clearRect",
        "fillRect",
        "drawImage",
        "save",
        "restore",
        "beginPath",
        "rect",
        "clip",
        "moveTo",
        "lineTo",
        "stroke",
        "translate",
        "rotate",
      ]) {
        context[name] = (...args) => calls.push([name, ...args]);
      }
      contexts.set(this, context);
    }
    return contexts.get(this);
  });
  return { contexts, motion, orientation, screenOrientation: globalThis.screen.orientation };
}

const firstPart = {
  name: "景深长度标注",
  action: "sketch",
  bounds: [10, 10, 300, 100],
  focus_bounds: [10, 10, 300, 100],
  mask: "mask.png",
  start: 2,
  end: 5,
  direction: "left_to_right",
  has_hand: true,
  motion: [
    {
      points: [
        [20, 40],
        [120, 40],
        [120, 80],
      ],
      width: 12,
      draw: true,
      start: 0,
      end: 0.8,
    },
    {
      points: [
        [120, 80],
        [20, 80],
      ],
      width: 12,
      draw: false,
      start: 0.8,
      end: 1,
    },
  ],
  fallback_pixels: 0,
  fallback_ratio: 0,
};

function illustratedRoutes(id, { status = "ready", assetError = false } = {}) {
  const path = `/api/v1/easy-lessons/${id}`;
  const asset = (name) => `easy-lessons/${id}/visual/assets/${name}`;
  const sceneUrl = asset("1".repeat(24));
  const sketchUrl = asset("2".repeat(24));
  const wipeUrl = asset("3".repeat(24));
  const secondUrl = asset("4".repeat(24));
  const fadeUrl = asset("5".repeat(24));
  const layerUrl = asset("6".repeat(24));
  const scenes = [
    {
      scene_id: "focus-zone",
      start: 2,
      end: 7,
      visual_goal: "景深范围示意图",
      width: 768,
      height: 432,
      image_url: sceneUrl,
      parts: [
        { ...firstPart, mask_url: sketchUrl },
        { ...firstPart, name: "光轴", action: "wipe", start: 5, end: 7, mask_url: wipeUrl },
      ],
    },
    {
      scene_id: "lens",
      start: 10,
      end: 14,
      visual_goal: "光圈大小对比图",
      width: 768,
      height: 432,
      image_url: secondUrl,
      parts: [
        {
          ...firstPart,
          name: "光圈",
          action: "fade",
          start: 10,
          end: 14,
          mask_url: fadeUrl,
          image_url: layerUrl,
        },
      ],
    },
  ];
  const visual = { status: "ready", progress: null, error: null, manifest: { version: 1, scenes } };
  const counts = new Map();
  const routes = {
    [`GET ${path}`]: {
      ...lesson,
      id,
      presentation_mode: "illustrated",
      visual_status: status,
    },
    [`GET ${path}/visual`]: visual,
    [`GET ${path}/audio`]: () =>
      new Response("audio", { headers: { "Content-Type": "audio/mpeg" } }),
    [`GET ${path}/timeline`]: {
      version: 1,
      beats: [
        {
          beat: 1,
          start: 2,
          end: 7,
          text: "收小光圈可以扩大景深。",
          sentences: [{ start: 2, end: 7, text: "收小光圈可以扩大景深。" }],
        },
      ],
      total_beats: 1,
      is_complete: true,
    },
    [`POST ${path}/playback-started`]: () => new Response(null, { status: 204 }),
    [`GET /api/v1/chat-attachments/lesson/${id}/files`]: [],
    [`GET /api/v1/chat-attachments/lesson/${id}/materials`]: { materials: [] },
  };
  for (const url of [sceneUrl, sketchUrl, wipeUrl, secondUrl, fadeUrl, layerUrl]) {
    routes[`GET /api/v1/${url}`] = () => {
      counts.set(url, (counts.get(url) ?? 0) + 1);
      return assetError && url === sketchUrl
        ? new Response(null, { status: 404 })
        : new Response("png", { headers: { "Content-Type": "image/png" } });
    };
  }
  return { paths: path, counts, routes, visual };
}

function seekIllustration(seconds) {
  fireEvent.change(screen.getByRole("slider", { name: "播放进度" }), {
    target: { value: String(seconds) },
  });
  assert.equal(fixtureAudio[0].currentTime, seconds);
}

test("illustrated playback follows the audio clock during seeks and reduced-motion transitions", async (t) => {
  const { contexts, motion } = mockIllustrationBrowser(t);
  const id = "10000000-0000-0000-0000-000000000001";
  const { counts, routes } = illustratedRoutes(id);
  mockApi(routes);
  const user = renderPlayer(`/scenes/lesson/${id}?view=original`);
  await user.click(await screen.findByRole("button", { name: "暂停" }));
  const canvas = await screen.findByLabelText("景深范围示意图");
  assert.equal(screen.getByRole("main").dataset.routeSearch, "");
  assert.equal(canvas.dataset.phase, "opening");
  seekIllustration(3);
  await waitFor(() => assert.equal(canvas.dataset.action, "sketch"));
  assert.equal(canvas.dataset.handVisible, "true");
  assert.ok(Number(canvas.dataset.penX) > 20);
  assert.ok(contexts.get(canvas).calls.some(([name]) => name === "drawImage"));
  assert.equal(screen.getByLabelText("同步字幕").textContent, "收小光圈可以扩大景深。");
  await user.click(screen.getByRole("button", { name: "字幕" }));
  assert.equal(screen.getByLabelText("同步字幕").getAttribute("aria-hidden"), "true");

  seekIllustration(6);
  await waitFor(() => assert.equal(canvas.dataset.action, "wipe"));
  seekIllustration(9.2);
  await waitFor(() => assert.equal(canvas.dataset.phase, "transition"));
  assert.equal(canvas.dataset.eraserVisible, "true");
  await act(async () => {
    motion.matches = true;
    motion.dispatchEvent(new Event("change"));
  });
  assert.equal(canvas.dataset.phase, "scene");
  assert.equal(canvas.dataset.eraserVisible, "false");
  seekIllustration(11);
  await waitFor(() => assert.equal(canvas.dataset.action, "fade"));
  assert.equal(canvas.getAttribute("aria-label"), "光圈大小对比图");
  seekIllustration(3);
  await waitFor(() => assert.equal(canvas.getAttribute("aria-label"), "景深范围示意图"));
  assert.equal(canvas.dataset.action, "sketch");
  assert.deepEqual([...counts.values()], [1, 1, 1, 1, 1, 1]);
  await user.click(screen.getByRole("button", { name: "前进15秒" }));
  assert.equal(fixtureAudio[0].currentTime, 18);
  await user.click(screen.getByRole("button", { name: "后退15秒" }));
  assert.equal(fixtureAudio[0].currentTime, 3);
});

test("failed illustrations retry visibly, retain media errors and support fullscreen back", async (t) => {
  const { screenOrientation } = mockIllustrationBrowser(t);
  let fullscreen = null;
  Object.defineProperty(document, "fullscreenElement", {
    configurable: true,
    get: () => fullscreen,
  });
  window.HTMLElement.prototype.requestFullscreen = async function () {
    fullscreen = this;
  };
  document.exitFullscreen = async () => {
    fullscreen = null;
    document.dispatchEvent(new Event("fullscreenchange"));
  };
  t.after(() => {
    delete document.fullscreenElement;
    delete document.exitFullscreen;
    delete window.HTMLElement.prototype.requestFullscreen;
  });
  const id = "10000000-0000-0000-0000-000000000002";
  const { routes, paths, visual } = illustratedRoutes(id, { status: "failed", assetError: true });
  let attempts = 0;
  let retries = 0;
  routes[`GET ${paths}/visual`] = () =>
    ++attempts === 1
      ? { status: "failed", progress: null, error: "白板生成中断", manifest: null }
      : visual;
  routes[`POST ${paths}/visual/retry`] = () =>
    ++retries === 1 ? Response.json({ detail: "请稍后再试" }, { status: 409 }) : {};
  mockApi(routes);
  const user = renderPlayer(`/scenes/lesson/${id}`);
  assert.ok(await screen.findByText("白板生成中断"));
  assert.equal(fixtureAudio.length, 0);
  await user.click(screen.getByRole("button", { name: "重试图解" }));
  await waitFor(() => assert.equal(useToastStore.getState().message, "请稍后再试"));
  await user.click(screen.getByRole("button", { name: "重试图解" }));
  await screen.findByRole("button", { name: "暂停" });
  assert.match((await screen.findByRole("alert")).textContent, /画面加载失败/);
  assert.equal(attempts, 2);
  assert.equal(retries, 2);
  assert.equal(fixtureAudio.length, 1);
  await user.click(screen.getByRole("button", { name: "全屏观看" }));
  await screen.findByRole("button", { name: "退出全屏" });
  assert.ok(document.fullscreenElement);
  assert.deepEqual(
    screenOrientation.lock.mock.calls.map((call) => call.arguments),
    [["landscape"]],
  );
  await act(async () => assert.equal(dispatchBackInterceptors(), true));
  assert.ok(document.fullscreenElement === null);
  assert.equal(screenOrientation.unlock.mock.callCount(), 1);
  assert.ok(screen.getByRole("button", { name: "全屏观看" }));
});

test("illustrated lesson questions use the current caption and retry the same timed message", async (t) => {
  mockIllustrationBrowser(t);
  const id = "10000000-0000-0000-0000-000000000003";
  const { routes, paths } = illustratedRoutes(id);
  const sent = [];
  const emptyChat = { messages: [] };
  let historyCalls = 0;
  routes[`GET ${paths}/chat`] = () =>
    ++historyCalls === 1 ? Response.json({ detail: "稍后加载" }, { status: 400 }) : emptyChat;
  routes[`POST ${paths}/chat`] = async (request) => {
    const body = await request.json();
    sent.push(body);
    if (sent.length === 1) return Response.json({ detail: "回答暂不可用" }, { status: 503 });
    return {
      ...emptyChat,
      messages: [
        { seq: 1, role: "user", content: body.message, quote: body.quote, position_seconds: 3 },
        { seq: 2, role: "ai", content: "收小光圈使清晰的距离范围变大。" },
      ],
    };
  };
  mockApi(routes);
  const user = renderPlayer(`/scenes/lesson/${id}`);
  await screen.findByRole("button", { name: "暂停" });
  seekIllustration(3);
  await user.click(screen.getByRole("button", { name: "问一问" }));
  const chat = within(screen.getByRole("dialog", { name: "课程答疑" }));
  assert.equal(fixtureAudio[0].paused, true);
  await user.click(await chat.findByRole("button", { name: "重试" }));
  assert.ok(await chat.findByText("提问位置 · 0:03"));
  await user.click(chat.getByRole("button", { name: "这段话是什么意思？" }));
  await user.click(await chat.findByRole("button", { name: "重试" }));
  assert.ok(await chat.findByText("收小光圈使清晰的距离范围变大。"));
  assert.equal(chat.getAllByText("这段话是什么意思？").length, 1);
  assert.equal(sent.length, 2);
  assert.deepEqual(sent[0], sent[1]);
  assert.equal(sent[0].position_seconds, 3);
  assert.equal(sent[0].quote, "收小光圈可以扩大景深。");
  assert.ok(sent[0].request_id);
  await act(async () => assert.equal(dispatchBackInterceptors(), true));
  assert.ok(screen.queryByRole("dialog", { name: "课程答疑" }) === null);
  assert.ok(screen.getByRole("button", { name: "播放" }));
});

function audioResponse(body, status = 200) {
  return new Response(body, { status, headers: { "Content-Type": "audio/mpeg" } });
}

function lessonRoutes(id, details = {}) {
  const path = `/api/v1/easy-lessons/${id}`;
  const routes = {
    [`GET ${path}`]: { ...lesson, id, ...details },
    [`GET ${path}/audio`]: () => audioResponse("ready audio"),
    [`GET ${path}/timeline`]: { version: 1, beats: [], total_beats: 0, is_complete: true },
    [`POST ${path}/playback-started`]: () => new Response(null, { status: 204 }),
    [`GET /api/v1/chat-attachments/lesson/${id}/files`]: [],
    [`GET /api/v1/chat-attachments/lesson/${id}/materials`]: { materials: [] },
  };
  return { path, routes };
}

function moveAudio(audio, seconds) {
  audio.currentTime = seconds;
  audio.dispatchEvent(new Event("timeupdate"));
}

test("progressive audio joins byte ranges and resumes from the preceding segment without gaps", async () => {
  const id = "streaming-photography";
  const { path, routes } = lessonRoutes(id, {
    status: "preparing",
    script_text: "",
    sections_finalized: 1,
    audio_size_bytes: 4,
  });
  const ranges = [];
  const timelineOffsets = [];
  let checks = 0;
  routes[`GET ${path}/audio-check`] = () => {
    checks++;
    return {
      is_complete: checks >= 2,
      audio_size_bytes: checks >= 2 ? 8 : 4,
      sections_finalized: checks >= 2 ? 2 : 1,
      total_sections: 2,
      timeline_beats: checks >= 2 ? 2 : 1,
    };
  };
  routes[`GET ${path}/audio`] = (request) => {
    const range = request.headers.get("Range");
    ranges.push(range);
    assert.ok(["bytes=0-3", "bytes=4-7"].includes(range));
    return audioResponse(range === "bytes=0-3" ? "part" : "tail", 206);
  };
  routes[`GET ${path}/timeline`] = (_request, url) => {
    const offset = Number(url.searchParams.get("after_beat"));
    timelineOffsets.push(offset);
    return {
      version: 1,
      beats: [
        { start: 0, end: 15, text: "场景介绍。", sentences: [] },
        { start: 16, end: 25, text: "实例演示。", sentences: [] },
      ].slice(offset, checks >= 2 ? 2 : 1),
      total_beats: 2,
      is_complete: checks >= 2,
    };
  };
  mockApi(routes);
  renderPlayer(`/scenes/lesson/${id}`);
  assert.ok(await screen.findByText("边听边生成"));
  assert.ok(screen.queryByRole("slider", { name: "播放进度" }) === null);
  assert.ok(await screen.findByText("场景介绍。"));
  const first = fixtureAudio[0];
  await act(async () => {
    first.ended = true;
    first.paused = true;
    first.currentTime = 20;
    first.dispatchEvent(new Event("ended"));
  });
  await waitFor(() => assert.equal(fixtureAudio.length, 2));
  assert.ok(await screen.findByRole("button", { name: "暂停" }));
  const second = fixtureAudio[1];
  assert.equal(second.currentTime, 20);
  assert.equal(first.paused, true);
  assert.equal(first.src, undefined);
  assert.deepEqual(ranges, ["bytes=0-3", "bytes=4-7"]);
  assert.deepEqual(timelineOffsets, [0, 1]);
  await act(async () => {
    second.ended = true;
    second.paused = true;
    second.dispatchEvent(new Event("ended"));
  });
  assert.equal(useLessonPlayerStore.getState().playbackEnded, true);
  assert.equal(useLessonPlayerStore.getState().audioLoading, false);
});

test("listen completion excludes large seeks and reports the accumulated played intervals once", async (t) => {
  const id = "completion-photography";
  let time = Date.now();
  t.mock.method(Date, "now", () => time);
  const completion = [];
  const log = t.mock.method(console, "info", () => {});
  const { path, routes } = lessonRoutes(id);
  routes[`POST ${path}/complete`] = async (request) => {
    completion.push(await request.json());
    return new Response(null, { status: 204 });
  };
  mockApi(routes);
  const user = renderPlayer(`/scenes/lesson/${id}`);
  await screen.findByRole("button", { name: "暂停" });
  const audio = fixtureAudio[0];
  await act(async () => moveAudio(audio, 0));
  seekIllustration(83);
  await act(async () => {
    moveAudio(audio, 83);
    time += 6_000;
    moveAudio(audio, 89);
  });
  await user.click(screen.getByRole("button", { name: "暂停" }));
  assert.equal(completion.length, 0);
  const checkpoint = () => JSON.parse(localStorage.getItem(`lesson_coverage:${id}`));
  assert.deepEqual(checkpoint().intervals, [[83, 89]]);

  seekIllustration(0);
  await user.click(screen.getByRole("button", { name: "播放" }));
  await act(async () => {
    moveAudio(audio, 0);
    for (let seconds = 12; seconds <= 84; seconds += 12) {
      time += 12_000;
      moveAudio(audio, seconds);
    }
  });
  await waitFor(() => assert.equal(checkpoint().reported, true));
  assert.equal(completion.length, 1);
  assert.deepEqual(completion[0], {
    covered_ratio: 89 / 90,
    covered_seconds: 89,
    duration_seconds: 90,
  });
  assert.deepEqual(checkpoint().intervals, []);
  await user.click(screen.getByRole("button", { name: "暂停" }));
  assert.equal(completion.length, 1);
  assert.equal(log.mock.callCount(), 1);
});

test("illustrated controls allow landscape keyboard and touch without toggling on a cancelled drag", async (t) => {
  const { orientation } = mockIllustrationBrowser(t);
  orientation.matches = true;
  const previousPointer = window.PointerEvent;
  window.PointerEvent = class extends window.MouseEvent {
    constructor(type, options) {
      super(type, options);
      this.pointerId = options?.pointerId ?? 1;
      this.pointerType = options?.pointerType ?? "touch";
    }
  };
  t.after(() => {
    window.PointerEvent = previousPointer;
  });
  const id = "10000000-0000-0000-0000-000000000004";
  const { routes } = illustratedRoutes(id);
  mockApi(routes);
  const user = renderPlayer(`/scenes/lesson/${id}`);
  const stage = await screen.findByRole("button", { name: "显示或隐藏播放控制" });
  await screen.findByLabelText("景深范围示意图");
  const transport = screen.getByRole("region", { name: "播放控制" });
  assert.ok(transport.classList.contains("is-hidden"));
  stage.focus();
  await user.keyboard("{Enter}");
  assert.equal(transport.classList.contains("is-hidden"), false);
  await user.click(screen.getByRole("button", { name: "播放速度" }));
  const speed = within(screen.getByRole("dialog", { name: "播放倍速" }));
  await user.click(speed.getByRole("button", { name: "1.25 倍速" }));
  assert.equal(fixtureAudio[0].playbackRate, 1.25);
  assert.ok(screen.queryByRole("dialog", { name: "播放倍速" }) === null);

  fireEvent.pointerDown(stage, { clientX: 32, clientY: 40 });
  fireEvent.pointerCancel(stage);
  fireEvent.pointerUp(stage, { clientX: 32, clientY: 40 });
  assert.equal(transport.classList.contains("is-hidden"), false);
  fireEvent.pointerDown(stage, { clientX: 32, clientY: 40 });
  fireEvent.pointerUp(stage, { clientX: 50, clientY: 40 });
  assert.equal(transport.classList.contains("is-hidden"), false);
  fireEvent.pointerDown(stage, { clientX: 32, clientY: 40 });
  fireEvent.pointerUp(stage, { clientX: 33, clientY: 41 });
  assert.equal(transport.classList.contains("is-hidden"), true);
  await act(async () => {
    orientation.matches = false;
    orientation.dispatchEvent(new Event("change"));
  });
  assert.equal(transport.classList.contains("is-hidden"), false);
});

test("illustrated reopening reuses the cached manifest and images for the same revision", async (t) => {
  mockIllustrationBrowser(t);
  const id = "10000000-0000-0000-0000-000000000005";
  const { routes, paths, visual, counts } = illustratedRoutes(id);
  visual.manifest.revision = "rev-illustration";
  routes[`GET ${paths}`].visual_revision = "rev-illustration";
  let manifestCalls = 0;
  routes[`GET ${paths}/visual`] = () => {
    manifestCalls++;
    return visual;
  };
  mockApi(routes);
  const firstView = renderPlayer(`/scenes/lesson/${id}`);
  await screen.findByRole("button", { name: "暂停" });
  const canvas = await screen.findByLabelText("景深范围示意图");
  seekIllustration(3);
  await waitFor(() => assert.equal(canvas.dataset.action, "sketch"));
  seekIllustration(11);
  await waitFor(() => assert.equal(canvas.dataset.action, "fade"));
  assert.equal(manifestCalls, 1);
  assert.deepEqual([...counts.values()], [1, 1, 1, 1, 1, 1]);
  await firstView.click(screen.getByRole("button", { name: "返回" }));
  assert.ok(screen.getByRole("heading", { name: "课堂列表" }));
  await act(async () => useLessonPlayerStore.getState().stop());

  const secondView = renderPlayer(`/scenes/lesson/${id}`);
  await screen.findByRole("button", { name: "暂停" });
  const reopened = await screen.findByLabelText("景深范围示意图");
  fireEvent.change(screen.getByRole("slider", { name: "播放进度" }), { target: { value: "11" } });
  await waitFor(() => assert.equal(reopened.dataset.action, "fade"));
  assert.equal(manifestCalls, 1);
  assert.deepEqual([...counts.values()], [1, 1, 1, 1, 1, 1]);
  await secondView.click(screen.getByRole("button", { name: "返回" }));
});

test("leaving the player keeps the audio capsule while buffering and gives it independent controls", async () => {
  const id = "capsule-photography";
  const { path, routes } = lessonRoutes(id);
  let releaseAudio;
  const download = new Promise((resolve) => {
    releaseAudio = resolve;
  });
  let downloads = 0;
  routes[`GET ${path}/audio`] = async () => {
    downloads++;
    await download;
    return audioResponse("capsule test audio");
  };
  mockApi(routes);
  const user = renderPlayer(`/scenes/lesson/${id}`, { showCapsule: true });
  await screen.findByText("加载音频中");
  assert.ok(screen.queryByRole("complementary", { name: "轻松一课播放器" }) === null);
  await user.click(screen.getByRole("button", { name: "返回" }));
  const capsule = within(screen.getByRole("complementary", { name: "轻松一课播放器" }));
  assert.equal(capsule.getByRole("button", { name: "音频缓冲中" }).disabled, true);
  await act(async () => releaseAudio());
  await user.click(await capsule.findByRole("button", { name: "暂停播放" }));
  assert.equal(fixtureAudio[0].paused, true);
  assert.ok(screen.getByRole("heading", { name: "课堂列表" }));
  await user.click(capsule.getByRole("button", { name: "继续播放" }));
  await capsule.findByRole("button", { name: "暂停播放" });
  await user.click(capsule.getByRole("button", { name: "返回课堂播放：景深基础、光圈" }));
  assert.ok(await screen.findByRole("button", { name: "暂停" }));
  assert.ok(screen.queryByRole("complementary", { name: "轻松一课播放器" }) === null);
  assert.equal(fixtureAudio.length, 1);
  assert.equal(downloads, 1);
  await user.click(screen.getByRole("button", { name: "返回" }));
  await user.click(screen.getByRole("button", { name: "停止播放并关闭" }));
  assert.ok(screen.queryByRole("complementary", { name: "轻松一课播放器" }) === null);
  assert.equal(fixtureAudio[0].paused, true);
  assert.equal(fixtureAudio[0].src, undefined);
});

test("audio download failure leaves an enabled recovery action and retries the current class", async (t) => {
  const id = "retry-photography";
  const errors = t.mock.method(console, "error", () => {});
  const { path, routes } = lessonRoutes(id);
  let attempts = 0;
  routes[`GET ${path}/audio`] = () =>
    ++attempts === 1 ? new Response(null, { status: 503 }) : audioResponse("recovered");
  mockApi(routes);
  const user = renderPlayer(`/scenes/lesson/${id}`);
  const retry = await screen.findByRole("button", { name: "重试播放" });
  assert.equal(retry.disabled, false);
  assert.ok(screen.getByText("音频加载失败，请点重试"));
  assert.equal(fixtureAudio.length, 0);
  await user.click(retry);
  assert.ok(await screen.findByRole("button", { name: "暂停" }));
  assert.equal(attempts, 2);
  assert.equal(fixtureAudio.length, 1);
  assert.equal(errors.mock.callCount(), 1);
});

test("illustrated audio failures remain separate from the diagram and can resume in place", async (t) => {
  mockIllustrationBrowser(t);
  const id = "10000000-0000-0000-0000-000000000007";
  const log = t.mock.method(console, "error", () => {});
  const { routes, counts, paths } = illustratedRoutes(id);
  let attempts = 0;
  routes[`GET ${paths}/audio`] = () =>
    ++attempts === 1 ? new Response(null, { status: 503 }) : audioResponse("recovered");
  mockApi(routes);
  const user = renderPlayer(`/scenes/lesson/${id}`);
  const canvas = await screen.findByLabelText("景深范围示意图");
  const retry = await screen.findByRole("button", { name: "重试播放" });
  assert.equal(retry.disabled, false);
  assert.ok(await screen.findByText("音频加载失败，请点重试"));
  assert.ok(screen.queryByRole("button", { name: "重试图解" }) === null);
  await user.click(retry);
  await screen.findByRole("button", { name: "暂停" });
  seekIllustration(3);
  await waitFor(() => assert.equal(canvas.dataset.action, "sketch"));
  assert.equal(attempts, 2);
  assert.equal(log.mock.callCount(), 1);
  assert.deepEqual([...counts.values()], [1, 1, 1, 1, 1, 1]);
});

test("transcript follows actual audio until the reader scrolls away and can return to the active sentence", async (t) => {
  const { path, routes } = lessonRoutes("transcript-photography");
  routes[`GET ${path}/timeline`] = {
    version: 1,
    beats: [
      {
        start: 3,
        end: 19,
        text: "调整光圈。观察景深。",
        sentences: [
          { start: 3, end: 10, text: "调整光圈。" },
          { start: 10, end: 19, text: "观察景深。" },
        ],
      },
      { start: 25, end: 40, text: "第四点请结合示例复习。", sentences: [] },
    ],
    total_beats: 2,
    is_complete: true,
  };
  mockApi(routes);
  const user = renderPlayer("/scenes/lesson/transcript-photography");
  await screen.findByRole("button", { name: "暂停" });
  await screen.findByText("调整光圈。");
  const transcript = document.querySelector(".lesson-script");
  const scrollTo = t.mock.method(transcript, "scrollTo");
  transcript.getBoundingClientRect = () => new window.DOMRect(0, 100, 280, 320);
  const full = "调整光圈。";
  const readRange = t.mock.method(
    window.Range.prototype,
    "getBoundingClientRect",
    () => new window.DOMRect(0, transcript.scrollTop > 500 ? -20 : 130, 200, 20),
  );
  const audio = fixtureAudio[0];
  await act(async () => moveAudio(audio, 5));
  const active = () => transcript.querySelector(".script-sentence.current");
  assert.equal(active().textContent, full);
  assert.equal(active().querySelector(".sent-fill").textContent, "调");
  audio.currentTime = 8;
  await waitFor(() => assert.equal(active().querySelector(".sent-fill").textContent, "调整光"));
  assert.ok(readRange.mock.callCount() > 0);

  fireEvent.touchStart(transcript);
  transcript.scrollTop = 570;
  fireEvent.scroll(transcript);
  fireEvent.touchCancel(transcript);
  const back = await screen.findByRole("button", { name: "回到当前播放" });
  assert.ok(back.classList.contains("dir-up"));
  const priorScrolls = scrollTo.mock.callCount();
  fireEvent.click(back);
  assert.equal(scrollTo.mock.callCount(), priorScrolls + 1);
  assert.ok(!screen.queryByRole("button", { name: "回到当前播放" }));

  await act(async () => moveAudio(audio, 20));
  assert.equal(active(), null);
  seekIllustration(30);
  assert.ok(transcript.querySelector(".beat-current"));
  await user.click(screen.getByRole("button", { name: "暂停" }));
  const text = transcript.querySelector(".beat-current .sent-fill").textContent;
  await new Promise((resolve) => setTimeout(resolve, 50));
  assert.equal(transcript.querySelector(".beat-current .sent-fill").textContent, text);
});

test("lesson preparation polling detects a failed class and stops audio work before the first byte", async () => {
  const id = "preparation-failed";
  const { path, routes } = lessonRoutes(id, {
    status: "preparing",
    script_text: "",
    audio_size_bytes: 0,
    sections_finalized: 0,
  });
  let reads = 0;
  const preparingDetail = routes[`GET ${path}`];
  routes[`GET ${path}`] = () =>
    ++reads === 1 ? preparingDetail : { ...preparingDetail, status: "failed" };
  routes[`GET ${path}/audio-check`] = { audio_size_bytes: 0, is_complete: false };
  delete routes[`GET ${path}/audio`];
  mockApi(routes);
  renderPlayer(`/scenes/lesson/${id}`);
  assert.ok(await screen.findByText("正在生成文稿"));
  assert.ok(await screen.findByRole("button", { name: "重试播放" }, { timeout: 4500 }));
  assert.ok(screen.queryByText("边听边生成") === null);
  assert.equal(fixtureAudio.length, 0);
  // Both the script and the audio pipeline can discover the server's terminal state.
  assert.ok(reads >= 2);
});

test("a lesson detail network failure gives the user a path back to the library", async (t) => {
  const id = "classroom-unavailable";
  const { path, routes } = lessonRoutes(id);
  t.mock.method(console, "error", () => {});
  routes[`GET ${path}`] = () => Response.json({ detail: "课堂暂不可用" }, { status: 400 });
  mockApi(routes);
  const user = renderPlayer(`/scenes/lesson/${id}`);
  assert.ok(await screen.findByText("课堂加载失败"));
  await user.click(screen.getByRole("button", { name: "返回轻松一课" }));
  assert.ok(await screen.findByRole("heading", { name: "课堂列表" }));
  assert.equal(fixtureAudio.length, 0);
});
