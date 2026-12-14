/**
 * API client module.
 *
 * Wraps `ky` with base configuration for all backend requests.
 * Includes automatic token refresh on 401 via ky's retry mechanism,
 * and unified error messages for common HTTP errors.
 */

import { instanceUrl } from "@/services/instance";
import ky, { isHTTPError } from "ky";
import { useAuthStore } from "@/stores/auth";

export class AppError extends Error {
  status: number;
  detail: string;
  /** Parsed JSON response body (when available), including structured API errors. */
  data?: Record<string, unknown>;

  constructor(status: number, detail: string, data?: Record<string, unknown>) {
    super(detail);
    this.name = "AppError";
    this.status = status;
    this.detail = detail;
    this.data = data;
  }
}

export const API_BASE_URL = instanceUrl;

const apiPrefix = API_BASE_URL ? `${API_BASE_URL}/api/v1` : "/api/v1";

/** 带鉴权头的原生 fetch；Response 原样交给流式下载和会话管理调用方。 */
export async function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  const token = useAuthStore.getState().accessToken;
  if (token) headers.set("Authorization", `Bearer ${token}`);
  return fetch(`${apiPrefix}${path}`, { ...init, headers });
}

// Endpoints usable without a valid session. A 401 from these is a *business*
// error (e.g. wrong password) and must surface its own message instead of
// triggering the token-refresh retry / logout flow.
const AUTH_FREE_PATHS = [
  "/auth/login",
  "/auth/register",
  "/auth/options",
  "/auth/change-password",
  "/auth/refresh",
  "/auth/logout",
];

const api = ky.create({
  prefix: apiPrefix,
  timeout: 60_000,
  headers: {
    "Content-Type": "application/json",
  },
  retry: {
    limit: 1,
    statusCodes: [401],
    methods: ["get", "post", "put", "patch", "delete", "head", "options"],
  },
  hooks: {
    beforeRequest: [
      ({ request }) => {
        const token = useAuthStore.getState().accessToken;
        if (token && !request.headers.has("Authorization")) {
          request.headers.set("Authorization", `Bearer ${token}`);
        }
      },
    ],
    beforeRetry: [
      async ({ request }) => {
        // Don't retry auth endpoints themselves to avoid circular loops
        const url = request.url;
        if (url.includes("/auth/refresh") || url.includes("/auth/logout")) {
          throw new Error("Do not retry auth endpoints");
        }

        const result = await useAuthStore.getState().refreshAccessToken();
        if (result === "ok") {
          // Update the Authorization header with the new access token
          const newToken = useAuthStore.getState().accessToken;
          if (newToken) {
            request.headers.set("Authorization", `Bearer ${newToken}`);
          }
          return;
        }
        if (result === "auth") {
          // The store already cleared the session and redirected to /login;
          // abort the retry and surface a matching error for this request.
          // (ky propagates beforeRetry errors unchanged, skipping beforeError.)
          throw new AppError(401, "登录已过期，请重新登录");
        }
        // Transient failure (offline/timeout/5xx): do NOT log the user out
        throw new AppError(0, "网络连接失败，请检查网络后重试");
      },
    ],
    beforeError: [
      async ({ error }) => {
        if (isHTTPError(error)) {
          const status = error.response.status;
          const url = error.response.url;

          if (status === 401) {
            const data = error.data as { detail?: string } | undefined;
            if (AUTH_FREE_PATHS.some((p) => url.includes(p))) {
              // Business error on an unauthenticated endpoint (wrong password,
              // rate-limited code, ...): surface the backend message as-is.
              return new AppError(status, data?.detail ?? "请求未授权");
            }
            // Authenticated request still 401 after a successful refresh:
            // tokens are beyond repair, drop the session and redirect.
            useAuthStore.getState().logout();
            return new AppError(status, "登录已过期，请重新登录");
          }

          let detail = error.response.statusText;

          // pydantic 422 的 detail 是对象数组而非字符串: 直接塞进 AppError 会让
          // 渲染 error 的 UI 把对象当 React 子节点(线上炸过 #31), 只收字符串
          const data = error.data as { detail?: unknown } | undefined;
          if (typeof data?.detail === "string" && data.detail) detail = data.detail;
          else if (
            data?.detail &&
            typeof data.detail === "object" &&
            "message" in data.detail &&
            typeof data.detail.message === "string"
          )
            detail = data.detail.message;

          if (status === 503 || status === 502) {
            detail = "AI 服务暂时不可用，请稍后重试";
          } else if (status >= 500) {
            detail = "服务器内部错误";
          }

          return new AppError(status, detail, data);
        }

        // Network / timeout errors (not HTTP errors)
        const msg = error.message || "";
        if (msg.includes("timed out") || msg.includes("timeout")) {
          return new AppError(0, "请求超时，请稍后重试");
        }
        if (msg.includes("Network") || msg.includes("fetch") || msg.includes("Failed")) {
          return new AppError(0, "网络连接失败，请检查网络后重试");
        }

        return new AppError(0, error.message || "网络错误");
      },
    ],
  },
});

export default api;
