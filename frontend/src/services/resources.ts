import { Capacitor, registerPlugin } from "@capacitor/core";
import api from "./api";

export interface ResourceItem {
  id: string;
  // 兼容已保存的历史来源，所有资料使用同一种阅读方式。
  source: "wechat" | "bilibili" | "zhihu" | "web";
  title: string;
  publisher: string;
  url: string;
  cover_available: boolean;
  cover_version: string | null;
  icon_available?: boolean;
  site_name?: string;
  site_host?: string;
  content_at?: string | null;
}

export interface ResourceFeed {
  items: ResourceItem[];
  next_cursor: string | null;
  has_goals: boolean;
  collecting: boolean;
}

export function getResources(cursor?: string): Promise<ResourceFeed> {
  return api.get("resources", { searchParams: cursor ? { cursor } : undefined }).json();
}

export function getResourceCover(id: string, signal: AbortSignal): Promise<Blob> {
  return api.get(`resources/${id}/cover`, { signal }).blob();
}

const browser = registerPlugin<{
  open(options: { url: string; title: string }): Promise<void>;
}>("ResourceBrowser");

export async function openResource(item: ResourceItem): Promise<void> {
  const url = new URL(item.url);
  if (
    !["https:", "http:"].includes(url.protocol) ||
    !url.hostname ||
    url.username ||
    url.password ||
    url.port
  ) {
    throw new Error("资料地址无效");
  }
  if (Capacitor.isNativePlatform()) {
    await browser.open({ url: url.href, title: item.title });
  } else {
    window.open(url.href, "_blank", "noopener,noreferrer");
  }
}
