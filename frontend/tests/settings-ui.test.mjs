import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { act, mockApi, render, screen, userEvent, waitFor, within } from "./helpers/browser.mjs";

const { default: Account } = await import("../src/pages/Account.tsx");
const { default: Bookmarks } = await import("../src/pages/Bookmarks.tsx");
const { default: MascotSettings } = await import("../src/pages/MascotSettings.tsx");
const { default: Settings } = await import("../src/pages/Settings.tsx");
const { useAuthStore } = await import("../src/stores/auth.ts");
const { useMascotStore } = await import("../src/stores/mascot.ts");
const { useToastStore } = await import("../src/stores/toast.ts");
const { readCache, writeCache } = await import("../src/utils/localCache.ts");

const account = {
  id: "learner",
  username: "learner",
  nickname: "学习者",
};
const pages = [
  ["/account", Account],
  ["/bookmarks", Bookmarks],
  ["/settings/mascot", MascotSettings],
  ["/settings", Settings],
];

function renderPages(path) {
  render(
    h(
      MemoryRouter,
      { initialEntries: [path] },
      h(
        Routes,
        null,
        ...pages.map(([path, Component]) => h(Route, { key: path, path, element: h(Component) })),
      ),
    ),
  );
  return userEvent.setup();
}

function signedIn() {
  useAuthStore.getState().login("device-access", "device-refresh", account);
}

async function revoke(request) {
  assert.deepEqual(await request.json(), { refresh_token: "device-refresh" });
  return new Response(null, { status: 204 });
}

function accountRoutes(extra = {}) {
  return {
    "GET /api/v1/auth/me": (request) => {
      assert.equal(request.headers.get("Authorization"), "Bearer device-access");
      return { ...account, nickname: "重新同步的昵称" };
    },
    ...extra,
  };
}

afterEach(() => {
  useAuthStore.setState(useAuthStore.getInitialState());
  useMascotStore.setState(useMascotStore.getInitialState());
  useToastStore.setState(useToastStore.getInitialState());
});

test("settings refreshes the profile and retains the selected mascot on return", async () => {
  signedIn();
  mockApi(accountRoutes());
  const user = renderPages("/settings");
  assert.ok(await screen.findByText("重新同步的昵称"));
  assert.equal(screen.queryByRole("button", { name: /使用指南/ }), null);
  assert.equal(screen.queryByRole("progressbar", { name: "等级进度" }), null);
  assert.equal(screen.queryByRole("button", { name: /学习成长|会员|权益/ }), null);
  await user.click(screen.getByRole("button", { name: /虚拟形象\s*活字精灵/ }));
  assert.ok(screen.getByRole("radio", { name: "活字精灵" }).checked);
  await user.click(screen.getByRole("radio", { name: "负形小兽" }));
  assert.ok(screen.getByRole("heading", { name: "负形小兽" }));
  await user.click(screen.getByRole("button", { name: "返回" }));
  assert.ok(screen.getByRole("button", { name: /虚拟形象\s*负形小兽/ }));
  assert.equal(localStorage.getItem("cablab_mascot_v1"), "hollow");
});

test("logout confirmation clears the session even if server revocation is unavailable", async () => {
  signedIn();
  let revocations = 0;
  mockApi(
    accountRoutes({
      "POST /api/v1/auth/logout": async (request) => {
        revocations++;
        await revoke(request);
        return Response.json({ detail: "暂时无法撤销会话" }, { status: 503 });
      },
    }),
  );
  const user = renderPages("/settings");
  await screen.findByText("重新同步的昵称");
  const button = screen.getByRole("button", { name: "退出登录" });
  const dialog = () => within(screen.getByRole("alertdialog", { name: "退出当前账号？" }));
  await user.click(button);
  await user.click(dialog().getByRole("button", { name: "取消" }));
  assert.equal(revocations, 0);
  assert.equal(useAuthStore.getState().isAuthenticated, true);
  await user.click(button);
  await user.click(dialog().getByRole("button", { name: "退出登录" }));
  await waitFor(() => assert.equal(useAuthStore.getState().isAuthenticated, false));
  assert.equal(localStorage.getItem("access_token"), null);
  assert.equal(revocations, 1);
});

test("account deletion can be cancelled, retains credentials on failure and clears them after retry", async () => {
  signedIn();
  useMascotStore.getState().setSelected("fold");
  writeCache("private", "learning", 1, { draft: true });
  localStorage.setItem("question_draft:one", "private draft");
  const first = Promise.withResolvers();
  const requestOrder = [];
  mockApi(
    accountRoutes({
      "POST /api/v1/auth/delete-account": (request) => {
        requestOrder.push("delete");
        assert.equal(request.headers.get("Authorization"), "Bearer device-access");
        return requestOrder.length === 1 ? first.promise : { success: true };
      },
      "POST /api/v1/auth/logout": async (request) => {
        requestOrder.push("logout");
        return revoke(request);
      },
    }),
  );
  const user = renderPages("/settings");
  await user.click(screen.getByRole("button", { name: "账号与安全" }));
  assert.ok(screen.getByRole("heading", { name: "账号与安全" }));
  const open = screen.getByRole("button", { name: "注销账号" });
  const confirm = () => within(screen.getByRole("alertdialog", { name: "确认注销账号？" }));
  await user.click(open);
  await user.click(confirm().getByRole("button", { name: "再想想" }));
  assert.deepEqual(requestOrder, []);
  await user.click(open);
  await user.dblClick(confirm().getByRole("button", { name: "确认注销" }));
  await waitFor(() => assert.deepEqual(requestOrder, ["delete"]));
  first.resolve(Response.json({ detail: "资料仍在结算，请重试" }, { status: 409 }));
  await waitFor(() => assert.equal(useToastStore.getState().message, "资料仍在结算，请重试"));
  assert.equal(localStorage.getItem("access_token"), "device-access");
  assert.equal(useAuthStore.getState().isAuthenticated, true);
  await user.click(await confirm().findByRole("button", { name: "确认注销" }));
  await waitFor(() => assert.equal(useAuthStore.getState().isAuthenticated, false));
  assert.deepEqual(requestOrder, ["delete", "delete", "logout"]);
  assert.equal(useToastStore.getState().message, "账号已注销，期待与您再会");
  assert.equal(localStorage.getItem("refresh_token"), null);
  assert.equal(localStorage.getItem("question_draft:one"), null);
  assert.equal(readCache("private", "learning", 1), null);
  assert.equal(localStorage.getItem("cablab_mascot_v1"), "fold");
});

test("bookmarks lists only saved answers and removes every saved response for an unstarred question", async () => {
  signedIn();
  const response = {
    question_id: "same-question",
    kp_title: "景深",
    outline_domain: "摄影",
    question_type: "choice_single",
    question_content: { stem: "怎样增加景深？" },
    final_verdict: "ai_correct",
    answered_at: "2026-11-01T12:00:00Z",
    is_bookmarked: true,
  };
  let removes = 0;
  mockApi(
    accountRoutes({
      "GET /api/v1/history": (_request, url) => {
        assert.equal(url.searchParams.get("is_bookmarked"), "true");
        assert.equal(url.searchParams.get("offset"), "0");
        return {
          items: [1, 2].map((i) => ({ ...response, response_id: `answer-${i}` })),
          total: 2,
          offset: 0,
          limit: 20,
        };
      },
      "POST /api/v1/history/same-question/bookmark": () => {
        if (++removes === 1) return Response.json({ detail: "暂时无法取消收藏" }, { status: 503 });
        return { is_bookmarked: false };
      },
    }),
  );
  const user = renderPages("/settings");
  await user.click(screen.getByRole("button", { name: "我的收藏" }));
  assert.ok(await screen.findByText("共 2 道收藏"));
  assert.equal(screen.getAllByText(response.question_content.stem).length, 2);
  const stars = () => screen.getAllByRole("button", { name: "取消收藏" });
  await user.click(stars()[0]);
  await waitFor(() => assert.equal(useToastStore.getState().message, "操作失败，请重试"));
  assert.ok(stars().every((star) => star.getAttribute("aria-pressed") === "true"));
  await user.click(stars()[1]);
  assert.ok(await screen.findByText("暂无收藏题目"));
  assert.ok(screen.getByText("共 0 道收藏"));
  assert.equal(removes, 2);
  await user.click(screen.getByRole("button", { name: "返回" }));
  assert.ok(screen.getByRole("heading", { name: "我的" }));
});
