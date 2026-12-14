import assert from "node:assert/strict";
import { beforeEach, mock, test } from "node:test";
import { createElement as h, useState } from "react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { act, fireEvent, render, screen, within } from "./helpers/browser.mjs";

const { default: HomeGoalCarousel } = await import("../src/components/home/HomeGoalCarousel.tsx");
const { default: HomeCompanion } = await import("../src/components/home/HomeCompanion.tsx");
const { useMascotStore } = await import("../src/stores/mascot.ts");

const width = 360;
const motion = new window.EventTarget();
motion.matches = false;
window.matchMedia = globalThis.matchMedia = () => motion;

let intersections;
let scrolls;
globalThis.IntersectionObserver = class {
  constructor(callback) {
    this.notify = (isIntersecting) => callback([{ isIntersecting }]);
    this.disconnect = mock.fn();
    intersections.push(this);
  }
  observe() {}
};
globalThis.ResizeObserver = class {
  observe() {}
  disconnect() {}
};

// Supply measured geometry and scrolling only. The real carousel still settles and selects slides.
Object.defineProperties(window.HTMLElement.prototype, {
  offsetLeft: {
    configurable: true,
    get() {
      return this.dataset.goalId ? [...this.parentElement.children].indexOf(this) * width : 0;
    },
  },
  clientWidth: { configurable: true, get: () => width },
});
window.HTMLElement.prototype.scrollTo = function (options) {
  this.scrollLeft = options.left;
  scrolls.push(options);
};

beforeEach(() => {
  intersections = [];
  scrolls = [];
  motion.matches = false;
  useMascotStore.setState({ selected: "fold" });
});

const sql = {
  outline: { id: "sql", domain: "学习数据库" },
  planId: "sql-plan",
  hasPlan: true,
  pendingCount: 5,
  dailyOverview: { estimated_minutes: 6, new_count: 3, review_count: 2 },
};
const network = {
  outline: { id: "network", domain: "计算机网络" },
  hasPlan: false,
  pendingCount: 0,
  loadError: "网络中断，稍后重试",
};
const history = {
  outline: { id: "history", domain: "近代历史" },
  hasPlan: true,
  pendingCount: 0,
  todayStats: { answered: 5, new_count: 4, review_count: 1, correct_rate: 80 },
};

function Path() {
  return h("output", null, useLocation().pathname);
}

function showCarousel(items = [sql, network, history]) {
  const learn = mock.fn();
  const retry = mock.fn();
  const switchGoal = mock.fn();
  const select = mock.fn();
  function Carousel() {
    const [selectedId, setSelectedId] = useState(items[0].outline.id);
    return h(HomeGoalCarousel, {
      items,
      selectedId,
      onSelect(id) {
        select(id);
        setSelectedId(id);
      },
      onLearn: learn,
      onRetry: retry,
      onSwitch: switchGoal,
    });
  }
  render(h(MemoryRouter, null, h(Carousel), h(Path)));
  const track = screen.getByRole("region", { name: "学习目标，可左右滑动切换" });
  track.setPointerCapture = mock.fn();
  track.releasePointerCapture = mock.fn();
  track.hasPointerCapture = () => track.setPointerCapture.mock.callCount() > 0;
  return { track, learn, retry, switchGoal, select };
}

function settle(track) {
  fireEvent(track, new window.Event("scrollend"));
}

test("键盘切换学习目标，非当前卡片不可交互，失败与完成状态各有明确入口", () => {
  const { track, learn, retry, switchGoal } = showCarousel();
  assert.equal(track.children[1].hasAttribute("inert"), true);
  assert.ok(within(track).queryByRole("heading", { name: network.outline.domain }) === null);
  assert.ok(within(track).getByText(/复习 2 题 · 新知 3 题/));
  fireEvent.click(within(track).getByRole("button", { name: "开始学习" }));
  assert.equal(learn.mock.calls[0].arguments[0], sql);
  fireEvent.click(within(track).getByRole("button", { name: "切换" }));
  assert.equal(switchGoal.mock.callCount(), 1);

  fireEvent.keyDown(track, { key: "ArrowRight" });
  settle(track);
  assert.equal(track.dataset.currentGoal, "network");
  assert.equal(track.children[0].hasAttribute("inert"), true);
  assert.ok(within(track).getByText("网络中断，稍后重试"));
  fireEvent.click(within(track).getByRole("button", { name: "重新加载" }));
  assert.equal(retry.mock.callCount(), 1);

  fireEvent.keyDown(track, { key: "ArrowRight" });
  settle(track);
  assert.equal(track.dataset.currentGoal, "history");
  assert.ok(within(track).getByText(/正确率 80%/));
  assert.equal(within(track).getByRole("button", { name: "今日已完成" }).disabled, true);
  fireEvent.keyDown(track, { key: "ArrowRight" });
  settle(track);
  assert.equal(track.dataset.currentGoal, "history");
});

test("横滑期间不打开目标对话或提交选择，取消时回到当前目标", () => {
  const { track, select } = showCarousel();
  const companion = within(track).getByRole("button", { name: /目标对话/ });
  fireEvent.touchStart(companion, { touches: [{ clientX: 291, clientY: 42 }] });
  fireEvent.touchMove(companion, { touches: [{ clientX: 60, clientY: 46 }] });
  track.scrollLeft = width;
  fireEvent.scroll(track);
  settle(track);
  fireEvent.click(companion, { detail: 1 });
  assert.equal(screen.getByRole("status").textContent, "/");
  assert.equal(select.mock.callCount(), 0);

  fireEvent.touchCancel(track, { touches: [] });
  settle(track);
  assert.deepEqual(scrolls.at(-1), { left: 0, behavior: "instant" });
  assert.equal(track.dataset.currentGoal, "sql");

  fireEvent.touchStart(track, { touches: [{ clientX: 300, clientY: 42 }] });
  track.scrollLeft = width;
  fireEvent.touchEnd(track, { touches: [] });
  settle(track);
  assert.equal(track.dataset.currentGoal, "network");
  assert.deepEqual(
    select.mock.calls.map((call) => call.arguments[0]),
    ["network"],
  );
  fireEvent.click(within(track).getByRole("button", { name: /目标对话/ }), { detail: 0 });
  assert.equal(screen.getByRole("status").textContent, "/outlines/network/guided");
});

test("桌面横向拖动释放后切换目标，失去指针捕获时恢复并清理拖动态", () => {
  const { track } = showCarousel();
  const pointer = { pointerType: "mouse", pointerId: 1, button: 0 };
  const startDrag = () => {
    fireEvent.pointerDown(track, { ...pointer, clientX: 302, clientY: 50 });
    fireEvent.pointerMove(window, { ...pointer, clientX: 42, clientY: 52 });
    assert.equal(track.dataset.dragging, "true");
    assert.equal(track.scrollLeft, 260);
  };
  startDrag();
  fireEvent.lostPointerCapture(track, pointer);
  settle(track);
  assert.equal(track.dataset.dragging, undefined);
  assert.equal(track.scrollLeft, 0);
  assert.equal(track.dataset.currentGoal, "sql");

  startDrag();
  fireEvent.pointerUp(window, { ...pointer, clientX: 42, clientY: 52 });
  settle(track);
  assert.equal(track.dataset.dragging, undefined);
  assert.equal(track.dataset.currentGoal, "network");
});

test("学习伙伴轻点播放动作，取消按压、移出屏幕及减少动画时不误触", async (t) => {
  const cancel = mock.fn();
  const animate = mock.fn(() => ({ cancel }));
  Object.defineProperty(window.HTMLElement.prototype, "animate", {
    configurable: true,
    value: animate,
  });
  t.after(() => delete window.HTMLElement.prototype.animate);
  const mounted = render(h(HomeCompanion));
  const companion = screen.getByRole("button", { name: "和学习伙伴打个招呼" });
  fireEvent.pointerDown(companion, { clientX: 20, clientY: 20 });
  assert.equal(companion.dataset.pressed, "true");
  fireEvent.pointerMove(companion, { clientX: 20, clientY: 47 });
  fireEvent.click(companion, { detail: 1 });
  assert.equal(companion.dataset.pressed, "false");
  assert.equal(animate.mock.callCount(), 0);
  fireEvent.pointerDown(companion, { clientX: 20, clientY: 20 });
  fireEvent.pointerUp(companion, { clientX: 20, clientY: 20 });
  fireEvent.click(companion, { detail: 1 });
  assert.equal(animate.mock.callCount(), 1);

  await act(async () => intersections[0].notify(false));
  assert.equal(companion.dataset.motion, "paused");
  assert.equal(cancel.mock.callCount(), 1);
  fireEvent.click(companion);
  assert.equal(animate.mock.callCount(), 1);
  await act(async () => intersections[0].notify(true));
  assert.equal(companion.dataset.motion, "running");

  await act(async () => {
    motion.matches = true;
    motion.dispatchEvent(new window.Event("change"));
  });
  assert.equal(companion.dataset.motion, "paused");
  fireEvent.keyDown(companion, { key: "Enter" });
  assert.equal(companion.dataset.pointerFocus, "false");
  fireEvent.click(companion, { detail: 0 });
  assert.equal(animate.mock.callCount(), 1);
  mounted.unmount();
  assert.equal(intersections[0].disconnect.mock.callCount(), 1);
});
