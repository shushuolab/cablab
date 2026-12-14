import type { ResourceItem } from "@/services/resources";

/** 新快照优先，沿用接口中相同时间条目的顺序；刷新和翻页始终保持内容时间倒序。 */
export function mergeResourceItems(...pages: ResourceItem[][]): ResourceItem[] {
  const items = new Map<string, ResourceItem>();
  for (const page of pages) {
    for (const item of page) {
      if (!items.has(item.id)) items.set(item.id, item);
    }
  }
  const timestamp = (item: ResourceItem) => {
    const value = item.content_at ? Date.parse(item.content_at) : NaN;
    return Number.isFinite(value) ? value : -Infinity;
  };
  return [...items.values()].sort((left, right) => {
    const a = timestamp(left);
    const b = timestamp(right);
    return a === b ? 0 : a > b ? -1 : 1;
  });
}
