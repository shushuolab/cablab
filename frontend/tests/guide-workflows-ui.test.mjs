import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter } from "react-router-dom";
import { act, fireEvent, render, screen, waitFor } from "./helpers/browser.mjs";

const { default: AskGuide } = await import("../src/components/onboarding/AskGuide.tsx");
const { default: OnboardingCoordinator } =
  await import("../src/components/onboarding/OnboardingCoordinator.tsx");
const { useOnboardingStore } = await import("../src/stores/onboarding.ts");
const { dispatchBackInterceptors } = await import("../src/utils/backIntercept.ts");
const { isFirstRun, resetAllRuns } = await import("../src/utils/firstRun.ts");

globalThis.matchMedia = (media) => ({ ...window.matchMedia(media), matches: true });
globalThis.ResizeObserver = class {
  observe() {}
  disconnect() {}
};

beforeEach(() => {
  resetAllRuns();
  useOnboardingStore.setState(useOnboardingStore.getInitialState(), true);
});

test("问一问提示避开剪裁、模态框和输入焦点，系统返回完成本次引导", async (context) => {
  let left = -30;
  let clock = 1_000_000;
  context.mock.method(Date, "now", () => clock);
  context.mock.method(window, "setInterval", globalThis.setInterval);
  context.mock.method(window, "clearInterval", globalThis.clearInterval);
  context.mock.method(window.HTMLElement.prototype, "getBoundingClientRect", function () {
    if (this.matches("[data-guide='ask']")) return new window.DOMRect(left, 52, 100, 32);
    if (this.matches("[data-scroll-window]")) return new window.DOMRect(16, 0, 300, 270);
    return new window.DOMRect(16, 36, 100, 32);
  });

  function GuideSurface({ busy }) {
    return h(
      MemoryRouter,
      { initialEntries: ["/history/question-17"] },
      h(OnboardingCoordinator),
      h(
        "div",
        { "data-scroll-window": "", style: { overflow: "auto" } },
        h("button", { "data-guide": "ask" }, "问一问"),
        h("textarea", { "aria-label": "编辑学习笔记" }),
        h(AskGuide, { ready: true, entered: false, group: "history" }),
      ),
      busy && h("div", { role: "dialog", "aria-label": "正在加载" }),
    );
  }
  const { rerender } = render(h(GuideSurface, { busy: false }));
  clock += 1_000;
  assert.equal(useOnboardingStore.getState().candidates.length, 0);
  left = 40;
  fireEvent.scroll(window);
  assert.ok(await screen.findByRole("dialog", { name: "问一问" }));

  rerender(h(GuideSurface, { busy: true }));
  assert.ok(screen.getByRole("dialog", { name: "正在加载" }));
  await waitFor(() => assert.ok(screen.queryByRole("dialog", { name: "问一问" }) === null));
  assert.equal(isFirstRun("feature:dispute_intro"), true);
  rerender(h(GuideSurface, { busy: false }));
  assert.ok(await screen.findByRole("dialog", { name: "问一问" }));

  const note = screen.getByRole("textbox", { name: "编辑学习笔记" });
  act(() => note.focus());
  await waitFor(() => assert.ok(screen.queryByRole("dialog", { name: "问一问" }) === null));
  assert.equal(document.activeElement === note, true);
  act(() => note.blur());
  assert.ok(await screen.findByRole("dialog", { name: "问一问" }));
  act(() => assert.equal(dispatchBackInterceptors(), true));
  assert.ok(screen.queryByRole("dialog", { name: "问一问" }) === null);
  assert.equal(isFirstRun("feature:dispute_intro"), false);
});
