import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter, Route, Routes, useLocation, useParams } from "react-router-dom";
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

const { default: LessonPanelPage } = await import("../src/pages/LessonPanelPage.tsx");
const { default: ListenedLessons } = await import("../src/pages/ListenedLessons.tsx");
const { default: SessionSummaryPage } = await import("../src/pages/SessionSummaryPage.tsx");
const { LESSON_COMPLETED_EVENT } = await import("../src/services/easyLesson.ts");
const { useToastStore } = await import("../src/stores/toast.ts");

const baseTime = new Date(2026, 9, 7, 10, 0, 0);
const photography = {
  id: "photography",
  domain: "摄影",
  status: "active",
  kp_stats: { total: 12 },
  knowledge_points: Array.from({ length: 12 }, (_, index) => ({
    id: `photo-${index}`,
    title: `摄影基础 ${String(index + 1).padStart(2, "0")}`,
    mastery_tag: ["mastered", "partial", "unknown"][index % 3],
  })),
};
const travel = {
  id: "travel",
  domain: "法语旅行",
  status: "active",
  kp_stats: { total: 1 },
  knowledge_points: [{ id: "greeting", title: "问候语", mastery_tag: "partial" }],
};
const idle = {
  status: "idle",
  preparing_lesson_id: null,
  preparing_sections_finalized: 0,
  preparing_kp_ids: [photography.knowledge_points[0].id],
  today_ready_lessons: [
    {
      lesson_id: "ready",
      kp_id: photography.knowledge_points[1].id,
      kp_ids: ["additional", photography.knowledge_points[1].id],
      kp_title: "已有摄影课",
      listened: true,
    },
  ],
  reservations: [],
};

const observations = new Map();
globalThis.IntersectionObserver = class {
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
};
window.HTMLElement.prototype.scrollTo ??= function ({ top, left }) {
  if (top !== undefined) this.scrollTop = top;
  if (left !== undefined) this.scrollLeft = left;
};

beforeEach((t) => {
  observations.clear();
  t.mock.timers.enable({ apis: ["Date", "setInterval"], now: baseTime });
  useToastStore.setState(useToastStore.getInitialState(), true);
});

function makeReservation(changes = {}) {
  return {
    id: "lesson-reservation",
    kp_id: "photo-0",
    kp_title: "预约的摄影课",
    kp_ids: ["photo-0"],
    outline_id: photography.id,
    scheduled_at: new Date(baseTime.getTime() + 40 * 60_000).toISOString(),
    start_generation_at: new Date(baseTime.getTime() + 20 * 60_000).toISOString(),
    duration_minutes: 5,
    status: "pending",
    presentation_mode: "audio",
    requirements: null,
    lesson_id: null,
    fail_reason: null,
    created_at: baseTime.toISOString(),
    ...changes,
  };
}
const apiFixtures = (extra) => ({
  "GET /api/v1/easy-lessons/status": idle,
  "GET /api/v1/lesson-reservations": { reservations: [] },
  "GET /api/v1/easy-lessons/library": { items: [], total: 0 },
  "GET /api/v1/outlines": { outlines: [photography, travel] },
  "GET /api/v1/outlines/photography": photography,
  "GET /api/v1/outlines/travel": travel,
  ...extra,
});

function PlayerDestination() {
  return h("h1", null, `播放器 ${useParams().lessonId}`);
}

function LocationOutput() {
  const { search } = useLocation();
  return h("output", { "aria-label": "当前筛选" }, search);
}

function renderApp(initialEntries = ["/scenes/lessons"]) {
  render(
    h(
      MemoryRouter,
      { initialEntries },
      h(
        Routes,
        null,
        h(Route, { path: "/scenes/lessons", element: h(LessonPanelPage) }),
        h(Route, { path: "/scenes/lessons/library", element: h(ListenedLessons) }),
        h(Route, { path: "/scenes/lesson/:lessonId", element: h(PlayerDestination) }),
        h(Route, { path: "/learn/summary/:sessionId", element: h(SessionSummaryPage) }),
      ),
      h(LocationOutput),
    ),
  );
  return userEvent.setup();
}

const dialog = (name) => within(screen.getByRole("dialog", { name }));

async function click(user, name, scope = screen) {
  const button = await scope.findByRole("button", { name });
  await waitFor(() => assert.equal(button.disabled, false));
  await user.click(button);
}

async function chooseReservationContent(user, selection = /摄影基础 01/) {
  await click(user, "预约收听");
  await click(user, /选择知识点/, dialog("预约课堂"));
  const picker = dialog("课堂内容");
  await click(user, selection, picker);
  await click(user, "确认课堂内容", picker);
  return dialog("预约课堂");
}

test("预约选择器限制为十个知识点，更换学习目标后清空旧选择", async () => {
  const requested = [];
  mockApi(
    apiFixtures({
      "GET /api/v1/outlines/travel": () => {
        requested.push(travel.id);
        return travel;
      },
    }),
  );
  const user = renderApp();
  await click(user, "预约收听");
  const booking = dialog("预约课堂");
  assert.equal(booking.getByRole("button", { name: "确认预约" }).disabled, true);
  await click(user, /选择知识点/, booking);
  const picker = dialog("课堂内容");
  assert.ok(picker.getByRole("button", { name: /摄影基础 01.*有课堂准备中/ }));
  assert.ok(picker.getByRole("button", { name: /摄影基础 02.*已有课堂可回放/ }));
  assert.ok(picker.getByRole("button", { name: /摄影基础 03.*未学习/ }));
  const search = picker.getByRole("searchbox", { name: "搜索知识点" });
  fireEvent.change(search, { target: { value: "无结果" } });
  assert.ok(picker.getByText("没有匹配的知识点"));
  fireEvent.change(search, { target: { value: "" } });
  for (let index = 0; index < 10; index++) {
    await click(user, new RegExp(photography.knowledge_points[index].title), picker);
  }
  await click(user, /摄影基础 11/, picker);
  assert.ok(picker.getByText("一堂课最多选择 10 个知识点"));
  assert.equal(
    picker.getByRole("button", { name: /摄影基础 11/ }).getAttribute("aria-pressed"),
    "false",
  );
  await click(user, /摄影基础 01/, picker);
  await click(user, /摄影基础 11/, picker);
  assert.ok(picker.getByText("已选 10 个知识点"));
  await click(user, /学习目标.*摄影/, picker);
  await click(user, /法语旅行/, dialog("选择学习目标"));
  assert.ok(await picker.findByRole("button", { name: /问候语/ }));
  assert.equal(picker.getByRole("button", { name: "确认课堂内容" }).disabled, true);
  await click(user, /问候语/, picker);
  await click(user, "确认课堂内容", picker);
  assert.ok(await dialog("预约课堂").findByRole("button", { name: /课堂内容.*问候语.*法语旅行/ }));
  assert.deepEqual(requested, [travel.id]);
});

test("预约重试复用请求标识，调整课时和形式后预留备课时间并进入预约安排", async () => {
  const writes = [];
  let saved = null;
  mockApi(
    apiFixtures({
      "POST /api/v1/lesson-reservations": async (request) => {
        const body = await request.json();
        writes.push(body);
        if (writes.length === 1) {
          return Response.json({ detail: "预约暂时无法保存" }, { status: 409 });
        }
        saved = makeReservation({
          ...body,
          kp_title: "摄影基础 01",
          kp_id: body.kp_ids[0],
        });
        return saved;
      },
      "GET /api/v1/lesson-reservations": (_, url) => {
        assert.equal(url.searchParams.get("include_cancelled"), "true");
        return { reservations: saved ? [saved] : [] };
      },
    }),
  );
  const user = renderApp();
  const booking = await chooseReservationContent(user);
  await click(user, "15 分钟", booking);
  await click(user, /画着讲/, booking);
  assert.equal(useToastStore.getState().message, "已调整收听时间，需预留 45 分钟备课");
  await click(user, "确认预约", booking);
  await waitFor(() => assert.equal(useToastStore.getState().message, "预约暂时无法保存"));
  await click(user, "确认预约", booking);
  const success = within(await screen.findByRole("dialog", { name: "预约成功" }));
  assert.ok(success.getByRole("heading", { name: "摄影基础 01" }));
  assert.equal(writes.length, 2);
  assert.deepEqual(writes[0], writes[1]);
  assert.deepEqual(writes[1], {
    request_id: writes[0].request_id,
    kp_ids: ["photo-0"],
    outline_id: photography.id,
    scheduled_at: new Date(baseTime.getTime() + 46 * 60_000).toISOString(),
    duration_minutes: 15,
    requirements: "",
    presentation_mode: "illustrated",
  });
  assert.match(writes[0].request_id, /^[\da-f-]{36}$/);
  await click(user, "查看预约", success);
  assert.ok(await screen.findByRole("button", { name: "查看预约：摄影基础 01" }));
  assert.equal(screen.getByRole("tab", { name: "预约安排" }).getAttribute("aria-selected"), "true");
  assert.equal(screen.getByLabelText("当前筛选").textContent, "?tab=reservations");
});

test("预约表单选择次日收听并在服务端校验后修改内容偏好", async () => {
  const writes = [];
  mockApi(
    apiFixtures({
      "POST /api/v1/lesson-reservations": async (request) => {
        const body = await request.json();
        writes.push(body);
        if (writes.length === 1) {
          return Response.json(
            {
              detail: "请缩小课堂范围",
              code: "LESSON_REQUIREMENT_INVALID",
              suggestion: "试着聚焦一个例子",
            },
            { status: 400 },
          );
        }
        return makeReservation(body);
      },
    }),
  );
  const user = renderApp();
  const booking = await chooseReservationContent(user);
  assert.equal(booking.getByRole("button", { name: "确认预约" }).disabled, false);
  await click(user, /更改时间/, booking);
  const clock = dialog("选择收听时间");
  const minutes = within(clock.getByRole("listbox", { name: "分" }));
  await click(user, "明天", clock);
  await user.click(minutes.getByRole("option", { name: "35" }));
  assert.ok(clock.getByText("明天 10:35"));
  await click(user, "确认时间", clock);
  await click(user, /内容偏好/, booking);
  let preferences = dialog("内容偏好");
  fireEvent.change(preferences.getByRole("textbox", { name: "内容偏好" }), {
    target: { value: "  讲完摄影的所有内容  " },
  });
  await click(user, "保存", preferences);
  await click(user, "确认预约", booking);
  const error = within(await booking.findByRole("alert"));
  assert.ok(error.getByText("请缩小课堂范围"));
  assert.ok(error.getByText("试着聚焦一个例子"));
  await click(user, "修改内容偏好", error);
  preferences = dialog("内容偏好");
  assert.equal(preferences.getByRole("textbox", { name: "内容偏好" }).value, "讲完摄影的所有内容");
  fireEvent.change(preferences.getByRole("textbox", { name: "内容偏好" }), {
    target: { value: "讲一个光圈的例子" },
  });
  await click(user, "保存", preferences);
  assert.ok(booking.queryByRole("alert") === null);
  await click(user, "确认预约", booking);
  assert.ok(await screen.findByRole("dialog", { name: "预约成功" }));
  assert.equal(writes.length, 2);
  assert.equal(writes[0].scheduled_at, new Date(2026, 9, 8, 10, 35, 0).toISOString());
  assert.equal(writes[1].scheduled_at, writes[0].scheduled_at);
  assert.notEqual(writes[1].request_id, writes[0].request_id);
  assert.equal(writes[1].requirements, "讲一个光圈的例子");
});

test("预约安排取消前需要确认，服务端失败后同一预约可重试", async () => {
  const reservation = makeReservation({ requirements: "用相机拍摄的例子" });
  let deletes = 0;
  mockApi(
    apiFixtures({
      "GET /api/v1/lesson-reservations": () => ({
        reservations: [{ ...reservation, status: deletes > 1 ? "cancelled" : "pending" }],
      }),
      "DELETE /api/v1/lesson-reservations/lesson-reservation": () =>
        ++deletes === 1
          ? Response.json({ detail: "预约暂时不能取消" }, { status: 409 })
          : new Response(null, { status: 204 }),
    }),
  );
  const user = renderApp(["/scenes/lessons/library?tab=reservations"]);
  const openDetails = async () => {
    await click(user, "查看预约：预约的摄影课");
    const details = dialog("预约详情");
    assert.ok(details.getByText("用相机拍摄的例子"));
    await click(user, "取消预约", details);
    return within(screen.getByRole("alertdialog", { name: "取消预约？" }));
  };
  let confirmation = await openDetails();
  await click(user, "保留预约", confirmation);
  assert.equal(deletes, 0);
  confirmation = await openDetails();
  await click(user, "取消预约", confirmation);
  await waitFor(() => assert.equal(useToastStore.getState().message, "预约暂时不能取消"));
  await click(user, "取消预约", confirmation);
  await waitFor(() => {
    assert.ok(screen.queryByRole("alertdialog", { name: "取消预约？" }) === null);
    assert.ok(screen.queryByRole("button", { name: "查看预约：预约的摄影课" }) === null);
  });
  assert.equal(deletes, 2);
  assert.equal(useToastStore.getState().message, "已取消预约");
});

test("会话复习预约使用后端选点理由，不发送手动知识点", async () => {
  let saved;
  mockApi(
    apiFixtures({
      "GET /api/v1/sessions/review-session/summary/detail": {
        outline_id: photography.id,
        unanswered_count: 0,
        total_answered: 3,
        correct_count: 2,
        correct_rate: 67,
        session_type: "normal",
        summary_status: "ready",
        summary_content: "{}",
        question_details: [{ kp_title: "光圈", answer_duration_seconds: 15 }],
      },
      "POST /api/v1/lesson-reservations/from-session": async (request) => {
        saved = await request.json();
        return makeReservation({ ...saved, selection_reason: "优先巩固本次答错的题目" });
      },
    }),
  );
  const user = renderApp(["/learn/summary/review-session"]);
  await click(user, "预约巩固课堂");
  const booking = dialog("预约巩固课堂");
  assert.equal(booking.getByRole("button", { name: /根据本次答题情况自动选择/ }).disabled, true);
  await click(user, "确认预约", booking);
  const success = within(await screen.findByRole("dialog", { name: "预约成功" }));
  assert.ok(success.getByText("优先巩固本次答错的题目"));
  assert.equal(saved.session_id, "review-session");
  assert.equal(saved.kp_ids, undefined);
  assert.equal(saved.outline_id, undefined);
  await click(user, "完成", success);
  assert.ok(await screen.findByRole("heading", { name: "轻松一课" }));
});

test("即时课堂直接使用实例音色，不加载目录或发送音色选择", async () => {
  let prepared;
  mockApi(
    apiFixtures({
      "POST /api/v1/easy-lessons/prepare": async (request) => {
        prepared = await request.json();
        return { status: "ready", lesson_id: "immediate-lesson" };
      },
    }),
  );
  const user = renderApp();
  await click(user, "即时生成");
  const picker = dialog("课堂内容");
  await click(user, /摄影基础 03/, picker);
  await click(user, "下一步", picker);
  const immediate = dialog("即时课堂");
  assert.equal(immediate.queryByRole("group", { name: "课堂形式" }), null);
  assert.equal(immediate.queryByRole("button", { name: /朗读音色/ }), null);
  await click(user, "开始准备课堂", immediate);
  assert.ok(await screen.findByRole("heading", { name: "播放器 immediate-lesson" }));
  assert.deepEqual(prepared, {
    kp_ids: ["photo-2"],
    outline_id: photography.id,
    request_id: prepared.request_id,
    duration_minutes: 5,
    requirements: "",
  });
});

function libraryItem(id, title, changes = {}) {
  return {
    id,
    lesson_id: `lesson-${id}`,
    kp_title: title,
    lesson_date: new Date().toISOString(),
    listened_at: null,
    status: "ready",
    duration_seconds: 330,
    ...changes,
  };
}

test("课堂记录首屏加载失败可重试，空状态回到课堂入口", async () => {
  let requests = 0;
  mockApi(
    apiFixtures({
      "GET /api/v1/easy-lessons/library": () =>
        ++requests === 1
          ? Response.json({ detail: "记录暂不可用" }, { status: 400 })
          : { total: 0, items: [] },
    }),
  );
  const user = renderApp(["/scenes/lessons/library"]);
  assert.ok(await screen.findByText("课堂加载失败"));
  await click(user, "重新加载");
  assert.ok(await screen.findByText("还没有音频课堂"));
  await click(user, "创建课堂");
  assert.ok(await screen.findByRole("heading", { name: "轻松一课" }));
});

test("课堂记录分页失败可重试，去重并响应播放完成事件", async () => {
  const offsets = [];
  const first = libraryItem("1", "同一天的课", { listened_at: new Date().toISOString() });
  const second = libraryItem("2", "生成失败的课", {
    lesson_id: null,
    status: "failed",
    lesson_date: "2021-02-03",
  });
  const third = libraryItem("3", "图解课", {
    presentation_mode: "illustrated",
    kp_titles: ["快门", "焦距"],
    duration_seconds: 0,
  });
  mockApi(
    apiFixtures({
      "GET /api/v1/easy-lessons/library": (_, url) => {
        const offset = Number(url.searchParams.get("offset"));
        offsets.push(offset);
        assert.equal(url.searchParams.get("limit"), "50");
        assert.equal(url.searchParams.get("include_failed"), "true");
        if (offset === 0) return { total: 3, items: [first, second] };
        assert.equal(offset, 2);
        if (offsets.length === 2) {
          return Response.json({ detail: "无法读取下一页" }, { status: 400 });
        }
        return { total: 3, items: [second, third] };
      },
    }),
  );
  const user = renderApp(["/scenes/lessons/library"]);
  assert.ok(await screen.findByRole("button", { name: "同一天的课，已听完" }));
  assert.ok(screen.getByRole("article", { name: "生成失败的课，生成失败" }));
  assert.ok(screen.getByRole("heading", { name: "2021年2月3日" }));
  const observed = await waitFor(() => {
    const listEnd = [...observations].find(([node]) => node.matches(".sound-library-end"));
    assert.ok(listEnd, "the library should observe the end of the current page");
    return listEnd;
  });
  await act(async () => {
    observed[1]([{ target: observed[0], isIntersecting: false }]);
    observed[1]([{ target: observed[0], isIntersecting: true }]);
    observed[1]([{ target: observed[0], isIntersecting: true }]);
  });
  assert.ok(await screen.findByText("更多课堂加载失败"));
  await click(user, "重试");
  assert.ok(await screen.findByRole("button", { name: "快门、焦距，未听完" }));
  assert.equal(screen.getAllByRole("article", { name: "生成失败的课，生成失败" }).length, 1);

  await act(async () => {
    window.dispatchEvent(
      new CustomEvent(LESSON_COMPLETED_EVENT, { detail: { lessonId: "lesson-3" } }),
    );
  });
  await click(user, "快门、焦距，已听完");
  assert.ok(await screen.findByRole("heading", { name: "播放器 lesson-3" }));
  assert.deepEqual(offsets, [0, 2, 2, 0]);
});

test("旧预约重新提交时继承课时和偏好，旧图解课堂仍可直接打开", async () => {
  const failedAudio = makeReservation({
    status: "failed",
    duration_minutes: 10,
    requirements: "用生活中的例子",
    kp_ids: ["photo-1", "photo-0"],
    fail_reason: "原课堂未能准备",
  });
  const failedIllustration = makeReservation({
    id: "failed-illustration",
    kp_title: "另一堂图解课",
    status: "failed",
    presentation_mode: "illustrated",
    lesson_id: "old-illustration",
  });
  const writes = [];
  let booked = null;
  mockApi(
    apiFixtures({
      "GET /api/v1/lesson-reservations": () => ({
        reservations: [failedAudio, failedIllustration, ...(booked ? [booked] : [])],
      }),
      "POST /api/v1/lesson-reservations": async (request) => {
        const body = await request.json();
        writes.push(body);
        booked = makeReservation({ ...body, id: "new-reservation", kp_title: "重约摄影课" });
        return booked;
      },
    }),
  );
  const user = renderApp(["/scenes/lessons/library?tab=reservations"]);
  await click(user, "查看预约：预约的摄影课");
  const old = dialog("预约详情");
  assert.ok(old.getByText("原课堂未能准备"));
  await click(user, "重新预约", old);
  const booking = dialog("预约课堂");
  assert.ok(await booking.findByRole("button", { name: /摄影基础 01、摄影基础 02/ }));
  assert.equal(
    booking.getByRole("button", { name: "10 分钟" }).getAttribute("aria-pressed"),
    "true",
  );
  assert.ok(booking.getByText("用生活中的例子"));
  await click(user, "确认预约", booking);
  await click(user, "完成", within(await screen.findByRole("dialog", { name: "预约成功" })));
  assert.ok(await screen.findByRole("button", { name: "查看预约：重约摄影课" }));
  assert.equal(writes.length, 1);
  assert.deepEqual(writes[0].kp_ids, ["photo-0", "photo-1"]);
  assert.equal(writes[0].duration_minutes, 10);
  assert.equal(writes[0].requirements, "用生活中的例子");
  await click(user, "查看预约：另一堂图解课");
  await click(user, "查看课堂", dialog("预约详情"));
  assert.ok(await screen.findByRole("heading", { name: "播放器 old-illustration" }));
});

test("预约备课详情区分图解和语音，停止图解后保留可播放的课堂", async () => {
  const illustrated = makeReservation({
    id: "visual-booking",
    kp_title: "图解摄影课",
    presentation_mode: "illustrated",
    lesson_id: "visual-ready",
    status: "generating",
    visual_progress: "正在绘制第 2 节",
    audio_ready: true,
  });
  const ready = { ...illustrated, status: "ready", visual_status: "cancelled" };
  let cancelled = false;
  mockApi(
    apiFixtures({
      "GET /api/v1/easy-lessons/status": () => ({
        ...idle,
        reservations: [cancelled ? ready : illustrated],
      }),
      "GET /api/v1/lesson-reservations": () => ({
        reservations: [cancelled ? ready : illustrated],
      }),
      "POST /api/v1/easy-lessons/visual-ready/visual/cancel": () => {
        cancelled = true;
        return { status: "cancelled" };
      },
    }),
  );
  const user = renderApp();
  const preparing = within(await screen.findByRole("region", { name: "正在准备的课堂" }));
  assert.ok(preparing.getByText("正在制作图解"));
  await click(user, "备课详情", preparing);
  const details = dialog("备课详情");
  assert.ok(details.getByText("正在绘制第 2 节"));
  assert.ok(details.queryByRole("button", { name: "停止图解" }) === null);
  await click(user, "关闭", details);
  await click(user, "我的课堂");
  await user.click(screen.getByRole("tab", { name: "预约安排" }));
  await click(user, "停止图解");
  await waitFor(() =>
    assert.equal(useToastStore.getState().message, "已停止图解制作，语音和原文已保留"),
  );
  assert.ok(await screen.findByText("还没有预约"));
  assert.equal(cancelled, true);
});

test("预约选择器在目标知识点读取失败时禁用确认并可重新加载", async () => {
  let requests = 0;
  mockApi(
    apiFixtures({
      "GET /api/v1/outlines/travel": () =>
        ++requests === 1 ? Response.json({ detail: "目标暂不可用" }, { status: 404 }) : travel,
    }),
  );
  const user = renderApp();
  await click(user, "预约收听");
  await click(user, /选择知识点/, dialog("预约课堂"));
  const picker = dialog("课堂内容");
  await click(user, /学习目标.*摄影/, picker);
  await click(user, /法语旅行/, dialog("选择学习目标"));
  assert.ok(await picker.findByText("知识点加载失败"));
  assert.equal(picker.getByRole("button", { name: "确认课堂内容" }).disabled, true);
  await click(user, "重新加载", picker);
  await click(user, /问候语/, picker);
  await click(user, "确认课堂内容", picker);
  assert.ok((await screen.findByRole("dialog", { name: "预约课堂" })).isConnected);
  assert.equal(requests, 2);
});

test("已排时间过期后禁止提交，改选时间才恢复预约", async (t) => {
  mockApi(apiFixtures());
  const user = renderApp();
  const booking = await chooseReservationContent(user);
  await act(async () => {
    t.mock.timers.tick(15 * 60_000);
  });
  assert.equal(booking.getByRole("button", { name: "确认预约" }).disabled, true);
  assert.ok(booking.getByText("请重新选择，至少提前 20 分钟预约"));
  await click(user, /更改时间/, booking);
  const clock = dialog("选择收听时间");
  assert.equal(clock.getByRole("button", { name: "确认时间" }).disabled, true);
  const hours = within(clock.getByRole("listbox", { name: "时" }));
  await user.click(hours.getByRole("option", { name: "11" }));
  await click(user, "确认时间", clock);
  assert.equal(booking.getByRole("button", { name: "确认预约" }).disabled, false);
});
