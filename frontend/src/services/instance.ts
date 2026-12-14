import { Capacitor } from "@capacitor/core";

const instanceKey = "cablab_community_server";
export const nativeInstance =
  Capacitor.isNativePlatform() && window.location.hostname === "localhost";
export const instanceUrl =
  (nativeInstance && localStorage.getItem(instanceKey)) ||
  String(import.meta.env.VITE_API_BASE_URL || "").replace(/\/+$/, "");

export function saveInstance(value: string): void {
  let url: URL;
  try {
    url = new URL(value.trim());
  } catch {
    throw new Error("请输入完整的 HTTPS 地址");
  }
  if (
    url.protocol !== "https:" ||
    url.username ||
    url.password ||
    url.pathname !== "/" ||
    url.search ||
    url.hash
  ) {
    throw new Error("请输入实例的 HTTPS 地址，可包含端口");
  }
  if (url.origin !== instanceUrl) {
    // Each native installation can connect to several independent servers in turn.
    // Remove credentials and cached user data before any requests to the new one.
    localStorage.clear();
    sessionStorage.clear();
  }
  localStorage.setItem(instanceKey, url.origin);
  window.location.reload();
}
