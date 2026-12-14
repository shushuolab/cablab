import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { createElement as h } from "react";
import { mockApi, render, screen } from "./helpers/browser.mjs";

const { default: App } = await import("../src/App.tsx");
const { useAuthStore } = await import("../src/stores/auth.ts");
const { useToastStore } = await import("../src/stores/toast.ts");

const profile = {
  id: "reader",
  nickname: "学习者",
  username: "reader",
};

afterEach(() => {
  useAuthStore.setState(useAuthStore.getInitialState());
  useToastStore.setState(useToastStore.getInitialState());
  history.replaceState(null, "", "/login");
});

test("cold opening a protected route redirects to login without loading private data", async () => {
  history.replaceState(null, "", "/outlines/private-goal/materials");
  mockApi({ "GET /api/v1/auth/options": { registration_enabled: false } });
  render(h(App));
  assert.ok(await screen.findByRole("heading", { name: "账号登录" }));
  assert.equal(location.pathname, "/login");
  assert.equal(screen.queryByRole("link", { name: "发现" }), null);
});

test("About displays 1.0.0 without update requests or stale release overlays", async () => {
  useAuthStore.getState().login("reader-access", "reader-refresh", profile);
  // Existing devices can retain old release data; it must never block this app.
  localStorage.setItem(
    "app_version_snapshot",
    JSON.stringify({ version: "99.0.0", force_update: true }),
  );
  localStorage.setItem("skipped_app_version", "99.0.0");
  history.replaceState(null, "", "/about");
  mockApi({
    "GET /api/v1/auth/me": (request) => {
      assert.equal(request.headers.get("Authorization"), "Bearer reader-access");
      assert.equal(request.headers.has("X-App-Version"), false);
      return profile;
    },
  });
  const { container } = render(h(App));
  assert.ok(await screen.findByText("v1.0.0"));
  assert.equal(screen.queryByRole("button", { name: /检查更新/ }), null);
  assert.equal(screen.queryByRole("alertdialog"), null);
  assert.equal(container.querySelector("[inert]"), null);
  assert.ok(screen.getByRole("button", { name: /开源许可证/ }));
  assert.equal(
    screen.getByRole("link", { name: "获取源码" }).href,
    "https://github.com/shushuolab/cablab",
  );
});
