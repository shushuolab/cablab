import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { act, fireEvent, mockApi, render, screen, userEvent, waitFor } from "./helpers/browser.mjs";

const { default: SceneHub } = await import("../src/pages/SceneHub.tsx");
const { useOnboardingStore } = await import("../src/stores/onboarding.ts");
const { useToastStore } = await import("../src/stores/toast.ts");
const { LESSON_COMPLETED_EVENT, LESSON_PREPARATION_STOPPED_EVENT } =
  await import("../src/services/easyLesson.ts");

const lessonStatus = { status: "idle", today_ready_lessons: [], reservations: [] };
const statusRequest = "GET /api/v1/easy-lessons/status";
const weak = {
  outline_id: "sound",
  outline_domain: "声音记录",
  kp_id: "gain",
  kp_title: "话筒增益",
  kp_description: "话筒增益应给突发峰值留出余量。",
};

beforeEach(() => {
  useOnboardingStore.setState(useOnboardingStore.getInitialState(), true);
  useToastStore.setState(useToastStore.getInitialState(), true);
});

function Destination() {
  const { pathname, state } = useLocation();
  const navigate = useNavigate();
  return h(
    "main",
    null,
    h("h1", null, pathname),
    state?.weakKp && h("p", null, state.weakKp.kp_title),
    h("button", { onClick: () => navigate(-1) }, "返回场景"),
  );
}

function renderHub() {
  render(
    h(
      MemoryRouter,
      { initialEntries: ["/scenes"] },
      h(
        Routes,
        null,
        h(Route, { path: "/scenes", element: h(SceneHub) }),
        h(Route, { path: "/scenes/*", element: h(Destination) }),
      ),
    ),
  );
  return userEvent.setup();
}

test("对答如流区分麦克风拒绝、无复习内容和读取失败，并在成功后传入待复习知识点", async (context) => {
  let checked = 0;
  let selected = 0;
  let stopped = 0;
  const probe = Promise.withResolvers();
  const devices = {
    async getUserMedia(options) {
      assert.deepEqual(options, { audio: true });
      if (++checked === 1) return probe.promise;
      return { getTracks: () => [{ stop: () => stopped++ }] };
    },
  };
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: devices });
  context.after(() => delete navigator.mediaDevices);
  context.mock.method(console, "error", () => {});
  mockApi({
    [statusRequest]: lessonStatus,
    "GET /api/v1/outlines/weak-kp": () => {
      if (++selected === 1) return null;
      if (selected === 2) return Response.json({ detail: "稍后再试" }, { status: 503 });
      return weak;
    },
  });
  const user = renderHub();
  const card = screen.getByRole("button", { name: /对答如流/ });
  await user.dblClick(card);
  assert.equal(card.disabled, true);
  assert.equal(card.getAttribute("aria-busy"), "true");
  assert.equal(checked, 1);
  await act(async () => probe.reject(new window.DOMException("denied", "NotAllowedError")));
  assert.equal(card.disabled, false);
  assert.equal(selected, 0);
  assert.equal(useToastStore.getState().message, "需要麦克风权限才能使用对答如流");

  await user.click(card);
  await waitFor(() => assert.equal(useToastStore.getState().message, "暂无可复习的知识点"));
  await user.click(card);
  await waitFor(() => assert.equal(useToastStore.getState().message, "准备数据失败，请重试"));
  await user.click(card);
  assert.ok(await screen.findByRole("heading", { name: "/scenes/flow/chat" }));
  assert.ok(screen.getByText(weak.kp_title));
  assert.equal(useOnboardingStore.getState().handled.includes("voice"), true);
  assert.equal(stopped, 3);
});

test("课堂状态更新预约、准备、首节与待收听数量，并可从课堂返回场景", async () => {
  let status = { ...lessonStatus, reservations: [{ status: "pending" }] };
  mockApi({ [statusRequest]: () => status });
  const user = renderHub();
  assert.ok(await screen.findByRole("button", { name: /收听已安排.*轻松一课/ }));
  status = { ...lessonStatus, status: "preparing", preparing_sections_finalized: 0 };
  fireEvent(window, new window.Event(LESSON_PREPARATION_STOPPED_EVENT));
  assert.ok(await screen.findByRole("button", { name: /课堂准备中.*轻松一课/ }));
  status = { ...status, preparing_sections_finalized: 1 };
  fireEvent(window, new window.Event(LESSON_COMPLETED_EVENT));
  assert.ok(await screen.findByRole("button", { name: /首节可收听.*轻松一课/ }));
  status = {
    ...lessonStatus,
    status: "ready",
    today_ready_lessons: [{ listened: false }, { listened: true }, { listened: false }],
  };
  fireEvent(window, new window.Event(LESSON_COMPLETED_EVENT));
  const lesson = await screen.findByRole("button", { name: /2 堂课可收听.*轻松一课/ });
  await user.click(lesson);
  assert.ok(screen.getByRole("heading", { name: "/scenes/lessons" }));
  await user.click(screen.getByRole("button", { name: "返回场景" }));
  assert.ok(await screen.findByRole("button", { name: /2 堂课可收听.*轻松一课/ }));
});

test("按压辩论入口后滑动会取消，键盘仍可进入辩论", async () => {
  mockApi({ [statusRequest]: lessonStatus });
  const user = renderHub();
  const title = screen.getByRole("heading", { name: "学习场景" });
  const debate = screen.getByRole("button", { name: /针锋相对/ });
  fireEvent.pointerDown(debate, { clientX: 12, clientY: 34 });
  assert.equal(debate.dataset.pressed, "true");
  fireEvent.pointerMove(debate, { clientX: 15, clientY: 58 });
  assert.equal(debate.dataset.pressed, "false");
  fireEvent.click(debate, { detail: 1 });
  assert.equal(title.isConnected, true);
  debate.focus();
  await user.keyboard("{Enter}");
  assert.ok(screen.getByRole("heading", { name: "/scenes/debate" }));
});
