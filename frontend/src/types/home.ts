import type { OutlineSummary } from "./outline";

export interface DailyOverview {
  new_count: number;
  review_count: number;
  estimated_minutes: number;
}

export interface TodayStats {
  answered: number;
  correct_rate: number;
  new_count: number;
  review_count: number;
  today_session_id?: string;
  today_session_summary_status?: string;
}

export interface OutlineWithPlan {
  outline: OutlineSummary;
  hasPlan: boolean;
  /** 计划或队列读取失败，不得当成今日完成。 */
  loadError?: string;
  planId?: string;
  pendingCount: number;
  /** 今日剩余时间预算（分钟）；预算耗尽为 0（保底债不计时间） */
  remainingMinutes?: number;
  dailyOverview?: DailyOverview;
  todayStats?: TodayStats;
  todaySessionId?: string;
  todaySessionSummaryStatus?: string;
}
