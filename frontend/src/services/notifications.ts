import { listLessonSchedules } from "./lessonSchedule";
/**
 * 本地通知服务 — 预约课堂到点提醒。
 *
 * 纯客户端机制 (@capacitor/local-notifications → AlarmManager + NotificationManager),
 * 不经任何第三方推送服务, 也不需要服务器下发: 预约创建时按 scheduled_at (收听时间)
 * 在本机排一个闹钟, 到点由系统弹通知 — 生成管线的目标本来就是"收听时间前就绪"。
 *
 * Android 需授权精确提醒; 部分 ROM 仍受后台限制和系统合批影响, 无法保证秒级送达。
 * 用户"强行停止"App 后闹钟会被系统清掉, 下次打开预约页时补排未来提醒。
 */

import { Capacitor } from "@capacitor/core";
import { LocalNotifications } from "@capacitor/local-notifications";
import { listReservations } from "./lessonReservation";
import { isFirstRun, markRun, pruneRunsBefore } from "@/utils/firstRun";

/** 通知渠道 id (Android 8+; 重要性等级用户可改, 创建后我方不可改, 一次定好) */
const CHANNEL_ID = "lessons";

/** 需要通知的最小信息 — Reservation 与 ReservationSummary 均满足 */
export interface ReservationNotifInput {
  id: string;
  kp_title: string;
  kp_titles?: string[];
  scheduled_at: string;
  lesson_id?: string | null;
  /** 失败或取消的预约不再提醒; 已就绪仍保留到点提醒 */
  status?: string;
}

const PLAYED_PREFIX = "lesson_reminder_played:";
const playedLessons = new Set<string>();
// 排程和取消串行执行, 避免播放与页面轮询同时发生时重新排回提醒。
let notificationWork: Promise<void> = Promise.resolve();

function runNotificationWork(work: () => Promise<void>): Promise<void> {
  notificationWork = notificationWork.then(work).catch(() => {
    // 通知失败不阻断预约和播放, 下次同步重试。
  });
  return notificationWork;
}

function hasPlayed(lessonId?: string | null): boolean {
  return !!lessonId && (playedLessons.has(lessonId) || !isFirstRun(PLAYED_PREFIX + lessonId));
}

function isNative(): boolean {
  return Capacitor.isNativePlatform();
}

/** UUID → 稳定的 31 位正整数 (插件的 notification id 必须是 int32) */
function notifId(reservationId: string): number {
  let h = 5381;
  for (let i = 0; i < reservationId.length; i++) {
    h = ((h << 5) + h + reservationId.charCodeAt(i)) | 0;
  }
  return h & 0x7fffffff || 1;
}

function notifBody(r: ReservationNotifInput): string {
  const title = r.kp_titles?.length ? r.kp_titles.join("、") : r.kp_title;
  // from-session 预约的知识点由 AI 课后选定, 创建时还没有标题
  if (!title) return "你的巩固课堂已备好，点击开始收听";
  return `「${title}」已备好，点击开始收听`;
}

/** 创建通知渠道; 应用启动时调用一次, 幂等。 */
export async function initLessonNotifications(): Promise<void> {
  if (!isNative()) return;
  try {
    await LocalNotifications.createChannel({
      id: CHANNEL_ID,
      name: "轻松一课",
      description: "预约课堂到点提醒",
      importance: 4, // IMPORTANCE_HIGH: 横幅 + 声音
    });
  } catch {
    // 渠道创建失败不阻断启动
  }
}

/**
 * 确保通知权限 (Android 13+ 运行时权限)。
 * 时机: 用户首次确认预定时调用 — 有上下文, 通过率高, 不在启动时打扰。
 * 已拒绝过则系统不再弹窗, 直接返回 false; 预约本身不受影响 (静默降级)。
 */
export async function ensureNotificationPermission(): Promise<boolean> {
  if (!isNative()) return false;
  try {
    const cur = await LocalNotifications.checkPermissions();
    if (cur.display === "granted") return true;
    if (cur.display === "denied") return false;
    const res = await LocalNotifications.requestPermissions();
    return res.display === "granted";
  } catch {
    return false;
  }
}

/** 检查精确提醒权限; 后台同步只检查, 不主动打开系统设置。 */
export async function hasExactNotificationPermission(): Promise<boolean> {
  if (!isNative()) return false;
  if (Capacitor.getPlatform() !== "android") return true;
  try {
    const result = await LocalNotifications.checkExactNotificationSetting();
    return result.exact_alarm === "granted";
  } catch {
    return false;
  }
}

/** 仅在用户确认预约或点击开启提醒时调用。 */
export async function ensureExactNotificationPermission(): Promise<boolean> {
  if (await hasExactNotificationPermission()) return true;
  if (!isNative() || Capacitor.getPlatform() !== "android") return false;
  try {
    const result = await LocalNotifications.changeExactNotificationSetting();
    return result.exact_alarm === "granted";
  } catch {
    return false;
  }
}

/** 为未来预约排精确到点通知; 未获授权时不降级为可能严重延迟的非精确闹钟。 */
export function scheduleReservationNotification(r: ReservationNotifInput): Promise<void> {
  if (!isNative()) return Promise.resolve();
  return runNotificationWork(() => scheduleNotification(r));
}

async function scheduleNotification(r: ReservationNotifInput): Promise<void> {
  if (hasPlayed(r.lesson_id) || r.status === "failed" || r.status === "cancelled") return;
  const at = new Date(r.scheduled_at);
  if (Number.isNaN(at.getTime()) || at.getTime() <= Date.now()) return;
  if (!(await hasExactNotificationPermission())) return;
  try {
    await LocalNotifications.schedule({
      notifications: [
        {
          id: notifId(r.id),
          title: "轻松一课已备好",
          body: notifBody(r),
          schedule: { at, allowWhileIdle: true },
          isExactNotification: true,
          isExactMandatory: true,
          channelId: CHANNEL_ID,
          smallIcon: "ic_stat_notify",
          extra: { reservationId: r.id, lessonId: r.lesson_id, exactReminder: true },
        },
      ],
    });
  } catch {
    // 排程失败不阻断业务流程
  }
}

/** 取消预约提醒, 同时移除可能刚刚到达通知栏的提醒。 */
async function cancelNotifications(notifications: { id: number }[]): Promise<void> {
  if (notifications.length === 0) return;
  await LocalNotifications.cancel({ notifications });
  const ids = new Set(notifications.map((n) => n.id));
  const delivered = await LocalNotifications.getDeliveredNotifications();
  const matching = delivered.notifications.filter((n) => ids.has(n.id));
  if (matching.length > 0) {
    await LocalNotifications.removeDeliveredNotifications({ notifications: matching });
  }
}

export function cancelReservationNotification(reservationId: string): Promise<void> {
  if (!isNative()) return Promise.resolve();
  return runNotificationWork(() => cancelNotifications([{ id: notifId(reservationId) }]));
}

/** 真正开始播放后取消提醒; 标记跨重启保留, 后续刷新不再补排。 */
export async function cancelLessonNotification(lessonId: string): Promise<void> {
  if (!isNative()) return;
  playedLessons.add(lessonId);
  markRun(PLAYED_PREFIX + lessonId);
  pruneRunsBefore(PLAYED_PREFIX, Date.now() - 30 * 24 * 60 * 60 * 1000);
  await runNotificationWork(async () => {
    // 先按本机映射取消, 缓存音频离线播放时也能生效。
    const pending = await LocalNotifications.getPending();
    await cancelNotifications(
      pending.notifications
        .filter((n) => n.extra?.lessonId === lessonId)
        .map((n) => ({ id: n.id })),
    );
  });
  // 网络请求放在原生操作队列外, 避免慢请求阻塞其他课堂的取消。
  try {
    const reservations = await listReservations();
    await runNotificationWork(() =>
      cancelNotifications(
        reservations.filter((r) => r.lesson_id === lessonId).map((r) => ({ id: notifId(r.id) })),
      ),
    );
  } catch {
    // 离线时已经取消本机能识别的提醒, 其余留给下次同步。
  }
}

/**
 * 使用独立预约接口同步通知, 不能使用隐藏了 ready 预约的页面摘要。
 * 已就绪但未播放仍提醒; 已播放/失败/取消才清除。
 * 已过预约时间的已有闹钟保留, 允许系统延迟投递, 不重新排程。
 */
export async function syncReservationNotifications(): Promise<void> {
  if (!isNative()) return;
  await syncDailyLessonNotifications();
  let reservations: Awaited<ReturnType<typeof listReservations>>;
  try {
    reservations = await listReservations();
  } catch {
    return;
  }
  return runNotificationWork(async () => {
    const pending = await LocalNotifications.getPending();
    const byId = new Map(reservations.map((r) => [notifId(r.id), r]));
    const stale = pending.notifications
      .filter((n) => {
        if (!n.extra?.reservationId) return false;
        const r = byId.get(n.id);
        return (
          (r && (r.status === "failed" || r.status === "cancelled" || hasPlayed(r.lesson_id))) ||
          hasPlayed(n.extra?.lessonId)
        );
      })
      .map((n) => ({ id: n.id }));
    await cancelNotifications(stale);
    // 列表有条数/日期限制, 缺席不等于已取消; 取消预约的入口会显式清除通知。
    for (const r of reservations) {
      if (r.daily_schedule_id) continue;
      const existing = pending.notifications.find((n) => n.id === notifId(r.id));
      if (
        !existing ||
        existing.extra?.lessonId !== r.lesson_id ||
        existing.extra?.exactReminder !== true
      ) {
        await scheduleNotification(r);
      }
    }
  });
}

/** 每日规则独立于执行实例提醒，文案不假定音频已就绪。 */
export async function syncDailyLessonNotifications(): Promise<void> {
  if (!isNative()) return;
  let rules: Awaited<ReturnType<typeof listLessonSchedules>>;
  try {
    rules = await listLessonSchedules();
  } catch {
    return;
  }
  await runNotificationWork(async () => {
    const pending = await LocalNotifications.getPending();
    await cancelNotifications(
      pending.notifications.filter((n) => n.extra?.dailyScheduleId).map((n) => ({ id: n.id })),
    );
    if (!(await hasExactNotificationPermission())) return;
    const permission = await LocalNotifications.checkPermissions();
    if (permission.display !== "granted") return;
    const notifications = rules
      .filter((r) => r.enabled && r.target_active)
      .map((r) => {
        const at = new Date(r.next_scheduled_at);
        return {
          id: notifId(`daily:${r.id}`),
          title: "到收听时间了",
          body: `「${r.domain}」今日课堂，点击查看`,
          channelId: CHANNEL_ID,
          schedule: {
            on: { hour: at.getHours(), minute: at.getMinutes() },
            repeats: true,
            allowWhileIdle: true,
          },
          extra: { dailyScheduleId: r.id, outlineId: r.outline_id },
        };
      });
    if (notifications.length) await LocalNotifications.schedule({ notifications });
  });
}
