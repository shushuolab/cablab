/**
 * 轻松一课 NEW 徽标 — 纯前端"点进去过"标记。
 *
 * 与后端 listened_at("听完"语义, 用于学习记录 / 内容摘要 / Agent 上下文)解耦:
 * 用户点进播放页徽标即消失, 无需听完、无需任何网络请求。
 *
 * 基于 firstRun 的设备级存储 (localStorage, 登出保留、卸载重装重置)。
 * 徽标只对"今日可收听"列表有意义, 标记 30 天后在写入时顺带清理,
 * 避免按课堂累积的 marker 无限增长。
 */

import { isFirstRun, markRun, pruneRunsBefore } from "@/utils/firstRun";

const PREFIX = "lesson_opened:";
const TTL_MS = 30 * 24 * 60 * 60 * 1000;

/** 该课堂是否从未点开过 (true → 显示 NEW 徽标)。 */
export function isLessonUnopened(lessonId: string): boolean {
  return isFirstRun(PREFIX + lessonId);
}

/** 记录该课堂已点开 (播放页挂载时调用), 并顺带清理过期标记。 */
export function markLessonOpened(lessonId: string): void {
  markRun(PREFIX + lessonId);
  pruneRunsBefore(PREFIX, Date.now() - TTL_MS);
}
