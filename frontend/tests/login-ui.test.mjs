import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { mockApi, render, screen, userEvent } from "./helpers/browser.mjs";

const { default: Login } = await import("../src/pages/Login.tsx");
const { useAuthStore } = await import("../src/stores/auth.ts");

const profile = {
  id: "learner",
  nickname: "学习者",
  username: "demo",
};
const tokens = {
  access_token: "access-example",
  refresh_token: "refresh-example",
  token_type: "bearer",
};

function renderLogin() {
  render(
    h(
      MemoryRouter,
      { initialEntries: ["/login"] },
      h(
        Routes,
        null,
        h(Route, { path: "/login", element: h(Login) }),
        h(Route, { path: "/", element: h("h1", null, "学习首页") }),
      ),
    ),
  );
  return userEvent.setup();
}

async function enterCredentials(user) {
  await user.type(screen.getByLabelText("用户名"), "demo");
  await user.type(screen.getByLabelText("密码"), "example-password");
}

afterEach(() => {
  useAuthStore.setState(useAuthStore.getInitialState());
});

test("password login surfaces an incorrect password then enters the learning home", async () => {
  let attempts = 0;
  mockApi({
    "GET /api/v1/auth/options": { registration_enabled: false },
    "POST /api/v1/auth/login": async (request) => {
      assert.deepEqual(await request.json(), { username: "demo", password: "example-password" });
      return ++attempts === 1
        ? Response.json({ detail: "用户名或密码错误" }, { status: 401 })
        : tokens;
    },
    "GET /api/v1/auth/me": (r) => {
      assert.equal(r.headers.get("Authorization"), "Bearer access-example");
      return profile;
    },
  });
  const user = renderLogin();
  await enterCredentials(user);
  assert.equal(screen.queryByRole("button", { name: "创建账号" }), null);
  const submit = screen.getByRole("button", { name: "登录", exact: true });
  await user.click(submit);
  assert.equal((await screen.findByRole("alert")).textContent, "用户名或密码错误");
  await user.click(submit);
  assert.ok(await screen.findByRole("heading", { name: "学习首页" }));
});

test("open registration creates an account and signs it in", async () => {
  mockApi({
    "GET /api/v1/auth/options": { registration_enabled: true },
    "POST /api/v1/auth/register": tokens,
    "GET /api/v1/auth/me": profile,
  });
  const user = renderLogin();
  await user.click(await screen.findByRole("button", { name: "创建账号" }));
  await enterCredentials(user);
  await user.click(screen.getByRole("button", { name: "注册并登录" }));
  assert.ok(await screen.findByRole("heading", { name: "学习首页" }));
});

test("更换实例后清除旧账号凭据、草稿和实例设置", async () => {
  const { saveInstance } = await import("../src/services/instance.ts");
  const originalWindow = globalThis.window;
  let reloads = 0;
  try {
    globalThis.window = {
      location: {
        reload() {
          reloads++;
        },
      },
    };
    localStorage.setItem("access_token", "previous-instance-token");
    localStorage.setItem("previous_instance_setting", "previous-instance-update");
    sessionStorage.setItem("draft", "previous-instance-draft");
    assert.throws(() => saveInstance("http://learn.example.org"), /HTTPS/);
    assert.equal(localStorage.getItem("access_token"), "previous-instance-token");
    saveInstance(" https://learn.example.org:8443/ ");
    assert.equal(localStorage.getItem("cablab_community_server"), "https://learn.example.org:8443");
    assert.equal(localStorage.getItem("access_token"), null);
    assert.equal(localStorage.getItem("previous_instance_setting"), null);
    assert.equal(sessionStorage.getItem("draft"), null);
    assert.equal(reloads, 1);
  } finally {
    globalThis.window = originalWindow;
  }
});
