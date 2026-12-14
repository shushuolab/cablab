/** 首页只加载学习与目标数据；掌握信息由掌握页独立承接。 */
import { getDashboardStats, getPlanTodayStats } from "@/services/stats";
import { listOutlines } from "@/services/outline";
import { getDailyQueue, getPlanForOutline } from "@/services/plan";
import type { DashboardStats } from "@/types/stats";
import type { OutlineWithPlan } from "@/types/home";

export interface HomeCachePayload {
  stats: DashboardStats | null;
  outlines: OutlineWithPlan[];
}

export async function refreshHomeData(): Promise<HomeCachePayload> {
  const [stats, outlines] = await Promise.all([
    getDashboardStats().catch(() => null),
    listOutlines(),
  ]);
  const items = await Promise.all(
    outlines
      .filter((o) => o.status === "active")
      .map(async (outline): Promise<OutlineWithPlan> => {
        const base = { outline, hasPlan: false, pendingCount: 0 };
        let plan;
        try {
          plan = await getPlanForOutline(outline.id);
        } catch {
          return { ...base, loadError: "暂时无法读取学习计划" };
        }
        if (!plan) return { ...base, loadError: "学习计划暂不可用" };
        const [queue, todayStats] = await Promise.all([
          getDailyQueue(plan.id).catch(() => null),
          getPlanTodayStats(plan.id).catch(() => null),
        ]);
        if (!queue)
          return {
            ...base,
            hasPlan: true,
            planId: plan.id,
            loadError: "暂时无法读取今日安排",
            todayStats: todayStats ?? undefined,
          };
        const newCount = queue.queue.filter((i) => i.is_new).length;
        return {
          outline,
          hasPlan: true,
          planId: plan.id,
          pendingCount: queue.total,
          remainingMinutes: queue.remaining_minutes,
          dailyOverview: {
            new_count: newCount,
            review_count: queue.total - newCount,
            estimated_minutes:
              queue.estimated_minutes ?? Math.max(newCount * 2 + queue.total - newCount, 5),
          },
          todayStats: todayStats ?? undefined,
          todaySessionId: todayStats?.today_session_id,
          todaySessionSummaryStatus: todayStats?.today_session_summary_status,
        };
      }),
  );
  return { stats, outlines: items };
}
