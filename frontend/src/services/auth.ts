import api from "@/services/api";

export interface LoginResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
}

export interface UserInfo {
  id: string;
  nickname: string;
  username: string;
}

/** 用户名 + 密码登录 */
export async function loginByPassword(username: string, password: string): Promise<LoginResponse> {
  // retry: 0 — a wrong-password 401 is a business error, not a stale session;
  // it must surface the backend message instead of the token-refresh flow.
  return api.post("auth/login", { json: { username, password }, retry: 0 }).json<LoginResponse>();
}

export function getAuthOptions() {
  return api.get("auth/options").json<{ registration_enabled: boolean }>();
}

export function registerAccount(username: string, password: string) {
  return api
    .post("auth/register", { json: { username, password }, retry: 0 })
    .json<LoginResponse>();
}

/** 拉取当前登录用户信息 */
export async function fetchMe(token: string): Promise<UserInfo> {
  return api.get("auth/me", { headers: { Authorization: `Bearer ${token}` } }).json<UserInfo>();
}

/** 注销账号（级联删除全部数据，不可恢复） */
export async function deleteAccount(): Promise<void> {
  await api.post("auth/delete-account").json();
}

export async function changePassword(current: string, next: string): Promise<void> {
  await api.post("auth/change-password", {
    json: { old_password: current, new_password: next },
    retry: 0,
  });
}
