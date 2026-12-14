import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { mockApi, waitFor } from "./helpers/browser.mjs";

const { useAuthStore } = await import("../src/stores/auth.ts");
const { default: api } = await import("../src/services/api.ts");

const profile = {
  id: "learner",
  nickname: "学习者",
  username: "demo",
};
const auth = () => useAuthStore.getState();

function signIn() {
  auth().login("old-access", "old-refresh", profile);
}

afterEach(() => {
  useAuthStore.setState(useAuthStore.getInitialState());
});

test("simultaneous expired requests share refresh and both retry with the new token", async () => {
  signIn();
  let refreshes = 0;
  let oldRequests = 0;
  let newRequests = 0;
  let finishRefresh;
  const pendingRefresh = new Promise((resolve) => {
    finishRefresh = resolve;
  });
  const protectedRequest = (data) => (request) => {
    if (request.headers.get("Authorization") === "Bearer old-access") {
      oldRequests++;
      return Response.json({ detail: "expired" }, { status: 401 });
    }
    assert.equal(request.headers.get("Authorization"), "Bearer new-access");
    newRequests++;
    return data;
  };
  mockApi({
    "GET /api/v1/auth/me": protectedRequest({ username: "learner" }),
    "GET /api/v1/settings": protectedRequest({ daily_minutes: 20 }),
    "POST /api/v1/auth/refresh": async (request) => {
      refreshes++;
      assert.deepEqual(await request.json(), { refresh_token: "old-refresh" });
      await pendingRefresh;
      return { access_token: "new-access", refresh_token: "new-refresh" };
    },
  });
  const pending = Promise.all([api.get("auth/me").json(), api.get("settings").json()]);
  await waitFor(() => assert.equal(refreshes, 1));
  assert.equal(oldRequests, 2);
  finishRefresh();
  assert.deepEqual(await pending, [{ username: "learner" }, { daily_minutes: 20 }]);
  assert.equal(newRequests, 2);
  assert.equal(refreshes, 1);
  assert.equal(localStorage.getItem("refresh_token"), "new-refresh");
  assert.equal(auth().isRefreshing, false);
});

test("a transient refresh failure retains the active session", async () => {
  signIn();
  mockApi({
    "POST /api/v1/auth/refresh": () => Response.json({ detail: "Unavailable" }, { status: 503 }),
  });
  assert.equal(await auth().refreshAccessToken(), "network");
  assert.equal(auth().accessToken, "old-access");
  assert.equal(auth().isAuthenticated, true);
  assert.equal(localStorage.getItem("refresh_token"), "old-refresh");
  assert.equal(auth().isRefreshing, false);
});

test("definitive refresh rejection clears credentials and the associated account cache", async () => {
  signIn();
  localStorage.setItem("cablab_cache:sample", "{}");
  mockApi({
    "POST /api/v1/auth/refresh": () => Response.json({ detail: "revoked" }, { status: 401 }),
  });
  assert.equal(await auth().refreshAccessToken(), "auth");
  assert.equal(auth().isAuthenticated, false);
  assert.equal(auth().user, null);
  assert.equal(localStorage.getItem("access_token"), null);
  assert.equal(localStorage.getItem("refresh_token"), null);
  assert.equal(localStorage.getItem("cablab_cache:sample"), null);
});
