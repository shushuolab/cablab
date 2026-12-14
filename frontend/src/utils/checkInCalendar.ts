import type { CheckInCalendar } from "@/types/stats";
import { getCheckInCalendar } from "@/services/stats";
import { getCacheGeneration, readCache, writeCache } from "./localCache";

const namespace = "check-ins";
const version = 1;
const inFlight = new Map<string, Promise<CheckInCalendar>>();

export function calendarToday(timezone: string, now = new Date()): string {
  const parts = new Intl.DateTimeFormat("en", {
    timeZone: timezone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(now);
  const part = (type: string) => parts.find((item) => item.type === type)!.value;
  return `${part("year")}-${part("month")}-${part("day")}`;
}

/** 跨天即过期；按服务端时区判断，不依赖手机所在时区。 */
export function readCheckInCache(scope: string): CheckInCalendar | null {
  const cached = readCache<CheckInCalendar>(namespace, scope, version);
  try {
    if (
      cached &&
      typeof cached.timezone === "string" &&
      Array.isArray(cached.checked_dates) &&
      cached.today === calendarToday(cached.timezone)
    )
      return cached;
  } catch {
    // 损坏的缓存按未命中处理。
  }
  return null;
}

/** 当天已打卡后不再请求；未打卡时每次打开刷新，并合并并发请求。 */
export async function loadCheckInCalendar(scope: string): Promise<CheckInCalendar> {
  const cached = readCheckInCache(scope);
  if (cached?.checked_dates.includes(cached.today)) return cached;
  const generation = getCacheGeneration();
  const key = `${scope}:${generation}`;
  const pending = inFlight.get(key);
  if (pending) return pending;
  const request = getCheckInCalendar()
    .then((data) => {
      if (generation !== getCacheGeneration()) throw new Error("缓存已失效");
      writeCache(namespace, scope, version, data);
      return data;
    })
    .finally(() => inFlight.delete(key));
  inFlight.set(key, request);
  return request;
}

/** 使用数字月份处理跨年；固定六行，翻月时弹层高度保持稳定。 */
export function checkInMonth(today: string, offset: number) {
  const [currentYear, currentMonth] = today.split("-").map(Number);
  const serial = currentYear! * 12 + currentMonth! - 1 + offset;
  const year = Math.floor(serial / 12);
  const month = ((serial % 12) + 12) % 12;
  const firstWeekday = (new Date(year, month, 1, 12).getDay() + 6) % 7;
  const days = new Date(year, month + 1, 0, 12).getDate();
  const prefix = `${year}-${String(month + 1).padStart(2, "0")}`;
  return {
    label: `${year}年${month + 1}月`,
    cells: Array.from({ length: 42 }, (_, index) => {
      const day = index - firstWeekday + 1;
      return day < 1 || day > days
        ? null
        : { day, date: `${prefix}-${String(day).padStart(2, "0")}` };
    }),
  };
}
