import type { ReservationSummary } from "@/services/easyLesson";
import { formatReservationTime } from "@/services/lessonReservation";

/** 首页只显示最近安排，完整管理留在“我的课堂”。 */
export function lessonArrangementSummary(
  reservations: ReservationSummary[],
): { title: string; detail: string } | null {
  const upcoming = reservations.filter(
    (item) =>
      (item.status === "pending" || item.status === "generating") &&
      Number.isFinite(Date.parse(item.scheduled_at)),
  );
  const [next] = upcoming.sort((a, b) => Date.parse(a.scheduled_at) - Date.parse(b.scheduled_at));
  if (!next) return null;
  return {
    title: `下次预约 · ${formatReservationTime(next.scheduled_at)}`,
    detail: `已预约 ${upcoming.length} 堂`,
  };
}
