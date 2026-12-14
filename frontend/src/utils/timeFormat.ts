/**
 * 通用时间/时长展示格式化 (设备本地时区)。
 *
 * 与 services/lessonReservation.ts 的 formatReservationTime (面向未来时间:
 * 今天/明天) 区分: 本模块面向"过去发生时间"与估算时长的展示。
 */

/** 资料内容时间：近四周用相对时间，否则同年显示月日、跨年显示年月日。 */
export function formatResourceTime(
  iso: string | null | undefined,
  now: number = Date.now(),
): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (!Number.isFinite(date.getTime())) return "";
  const elapsed = now - date.getTime();
  const minute = 60_000;
  const hour = 60 * minute;
  const day = 24 * hour;
  if (elapsed >= 0) {
    if (elapsed < minute) return "刚刚";
    if (elapsed < hour) return `${Math.floor(elapsed / minute)}分钟前`;
    if (elapsed < day) return `${Math.floor(elapsed / hour)}小时前`;
    if (elapsed < 7 * day) return `${Math.floor(elapsed / day)}天前`;
    if (elapsed < 28 * day) {
      const weeks = Math.floor(elapsed / (7 * day));
      return weeks === 1 ? "一周前" : `${weeks}周前`;
    }
  }
  const year = date.getFullYear() === new Date(now).getFullYear() ? "" : `${date.getFullYear()}年`;
  return `${year}${date.getMonth() + 1}月${date.getDate()}日`;
}

/**
 * 过去时间点: 今天 HH:mm / 昨天 HH:mm / M月D日 HH:mm / YYYY年M月D日 HH:mm (跨年)。
 * 无效日期返回 ""。
 */
export function formatPastDateTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";

  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  const time = `${hh}:${mm}`;

  const now = new Date();
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const startOfTarget = new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const dayDiff = Math.round((startOfTarget - startOfToday) / 86400000);

  if (dayDiff === 0) return `今天 ${time}`;
  if (dayDiff === -1) return `昨天 ${time}`;
  if (d.getFullYear() !== now.getFullYear()) {
    return `${d.getFullYear()}年${d.getMonth() + 1}月${d.getDate()}日 ${time}`;
  }
  return `${d.getMonth() + 1}月${d.getDate()}日 ${time}`;
}

/**
 * 过去日期 (无时刻): 今天 / 昨天 / M-D / YYYY-M-D (跨年)。
 * 用于空间紧凑的日期行 (如掌握页最近作答 chips)。无效日期返回 ""。
 */
export function formatPastDay(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";

  const now = new Date();
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const startOfTarget = new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const dayDiff = Math.round((startOfTarget - startOfToday) / 86400000);

  if (dayDiff === 0) return "今天";
  if (dayDiff === -1) return "昨天";
  if (d.getFullYear() !== now.getFullYear()) {
    return `${d.getFullYear()}-${d.getMonth() + 1}-${d.getDate()}`;
  }
  return `${d.getMonth() + 1}-${d.getDate()}`;
}

/**
 * 估算时长 (秒 → "N 分钟"): 后端 duration_seconds 按 350 字/分估算。
 * null/0/无效值返回 "" (调用方按需隐藏)。
 */
export function formatEstimatedDuration(seconds: number | null | undefined): string {
  if (!seconds || seconds <= 0 || !Number.isFinite(seconds)) return "";
  return `${Math.max(1, Math.round(seconds / 60))} 分钟`;
}
