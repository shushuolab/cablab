/**
 * Auth store: manages JWT access/refresh token pair and current user.
 *
 * Tokens are persisted to localStorage so they survive page refreshes.
 * Access tokens are short-lived (30 min); refresh tokens are long-lived (30 days).
 * Transparent token refresh happens via ky's retry mechanism in api.ts.
 *
 * Failure semantics of `refreshAccessToken` (callers must distinguish them):
 * - "ok"      — new token pair obtained
 * - "auth"    — refresh token missing/invalid/expired; the local session is
 *               cleared and the browser is redirected to /login
 * - "network" — transient failure (offline, timeout, server 5xx); the user
 *               stays logged in and the caller must NOT redirect to login
 */

import { create } from "zustand";
import api, { AppError, apiFetch } from "@/services/api";
import { clearAllAppCaches } from "@/utils/localCache";

export type RefreshResult = "ok" | "auth" | "network";

interface UserInfo {
  id: string;
  nickname: string;
  username: string;
}

interface AuthState {
  accessToken: string | null;
  refreshToken: string | null;
  user: UserInfo | null;
  isAuthenticated: boolean;
  isRefreshing: boolean;
  refreshPromise: Promise<RefreshResult> | null;

  login: (accessToken: string, refreshToken: string, user: UserInfo) => void;
  logout: () => Promise<void>;
  loadUser: () => Promise<void>;
  refreshAccessToken: () => Promise<RefreshResult>;
}

const getStoredAccessToken = (): string | null => {
  try {
    return localStorage.getItem("access_token");
  } catch {
    return null;
  }
};

const getStoredRefreshToken = (): string | null => {
  try {
    return localStorage.getItem("refresh_token");
  } catch {
    return null;
  }
};

/**
 * Drops the local session and jumps to the login page.
 *
 * Full-page navigation (not router `navigate`) on purpose: it also drops any
 * router history, so "back" from the login screen never lands on an
 * authenticated page. Safe to call multiple times.
 */
function endSession(set: (partial: Partial<AuthState>) => void): void {
  try {
    localStorage.removeItem("access_token");
    localStorage.removeItem("refresh_token");
  } catch {
    /* ignore */
  }
  clearAllAppCaches();
  set({
    accessToken: null,
    refreshToken: null,
    user: null,
    isAuthenticated: false,
    isRefreshing: false,
    refreshPromise: null,
  });
  // Already on the login page? Redirecting would reload it into an endless
  // loadUser -> 401 -> refresh-fail -> redirect loop.
  if (!window.location.pathname.startsWith("/login")) {
    window.location.href = "/login";
  }
}

export const useAuthStore = create<AuthState>((set, get) => ({
  accessToken: getStoredAccessToken(),
  refreshToken: getStoredRefreshToken(),
  user: null,
  // A refresh token alone still counts as logged in: loadUser() will silently
  // exchange it for a new pair. Only when neither exists is the user
  // unauthenticated (the route guard then shows the login page).
  isAuthenticated: !!(getStoredAccessToken() || getStoredRefreshToken()),
  isRefreshing: false,
  refreshPromise: null,

  login: (accessToken, refreshToken, user) => {
    localStorage.setItem("access_token", accessToken);
    localStorage.setItem("refresh_token", refreshToken);
    set({ accessToken, refreshToken, user, isAuthenticated: true });
  },

  logout: async () => {
    const rt = getStoredRefreshToken();
    // Best-effort server-side revocation; don't block on failure
    if (rt) {
      try {
        await apiFetch("/auth/logout", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ refresh_token: rt }),
        });
      } catch {
        /* ignore */
      }
    }
    endSession(set);
  },

  loadUser: async () => {
    let accessToken = get().accessToken;
    if (!accessToken && get().refreshToken) {
      // Access token was cleared but a refresh token survives: exchange it
      const result = await get().refreshAccessToken();
      // "auth" already cleared the session + redirected; "network" keeps state;
      if (result !== "ok") return;
      accessToken = get().accessToken;
    }
    if (!accessToken) return;
    try {
      const user = await api
        .get("auth/me", {
          headers: { Authorization: `Bearer ${accessToken}` },
        })
        .json<UserInfo>();
      // Read the latest access token from store (may have been refreshed by ky retry)
      const currentAccess = get().accessToken ?? accessToken;
      set({ accessToken: currentAccess, user, isAuthenticated: true });
    } catch (err) {
      if (err instanceof AppError && err.status === 401) {
        // Definitive auth failure (refreshAccessToken normally already cleared
        // the session + redirected); defensive fallback if not.
        set({ user: null, isAuthenticated: false });
        return;
      }
      // Network / timeout / 5xx: keep the session so the user is not logged
      // out by a flaky connection; pages render their own error states.
    }
  },

  refreshAccessToken: async () => {
    const state = get();

    // Mutex: if a refresh is already in-flight, wait for it
    if (state.isRefreshing && state.refreshPromise) {
      return state.refreshPromise;
    }

    const rt = getStoredRefreshToken();
    if (!rt) {
      // Nothing to restore — treat as logged out
      endSession(set);
      return "auth";
    }

    const promise = (async (): Promise<RefreshResult> => {
      try {
        const resp = await apiFetch("/auth/refresh", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ refresh_token: rt }),
        });

        if (!resp.ok) {
          // 4xx = refresh token invalid/expired/revoked (backend returns 401):
          // definitive auth failure, end the session and redirect to login.
          if (resp.status < 500) {
            endSession(set);
            return "auth";
          }
          // 5xx = server-side hiccup, transient like a network failure
          return "network";
        }

        const data = (await resp.json()) as {
          access_token: string;
          refresh_token: string;
        };

        localStorage.setItem("access_token", data.access_token);
        localStorage.setItem("refresh_token", data.refresh_token);
        set({
          accessToken: data.access_token,
          refreshToken: data.refresh_token,
        });
        return "ok";
      } catch {
        // fetch threw: offline / timeout / DNS — keep the session
        return "network";
      } finally {
        set({ isRefreshing: false, refreshPromise: null });
      }
    })();

    set({ isRefreshing: true, refreshPromise: promise });
    return promise;
  },
}));
