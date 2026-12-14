/**
 * Mastery tab data contract (GET /api/v1/stats/mastery).
 *
 * Mirrors backend `app/schemas/mastery.py` (snake_case, site convention).
 * Business semantics (see implementation plan "business flow line"):
 * - state buckets: solid (appointment in the future) / due (due today, owned
 *   by the daily learning line) / fading (overdue = debt, the only source
 *   for review-session queues);
 * - three numbers, three lifecycles: debt (live), round (frozen at session
 *   creation), remaining debt (recomputed at settlement).
 */

export type KpMemoryState = "solid" | "due" | "fading";

export interface MasteryForecast {
  kind: "improve" | "tomorrow" | "coverage" | "maintain" | "unstarted" | "resume" | "not_scheduled";
  source: "daily" | "supplement";
  questions: number | null;
  strength: number | null;
}

export interface GoalMastery {
  outline_id: string;
  title: string;
  status: string;
  plan_id: string | null;
  total_kps: number;
  practiced_kps: number;
  strength: number;
  assessment_available: boolean;
  review_count: number;
  review_questions: number;
  next_review_at: string | null;
  review_session_id: string | null;
  forecast: MasteryForecast;
  daily_remaining: number;
  daily_status: "not_started" | "in_progress" | "completed" | "unavailable";
}

export interface KpMastery {
  id: string;
  title: string;
  domain: string;
  outline_id: string;
  stage: "unassessed" | "learning" | "verified" | "stable" | "relearning";
  stage_label: string;
  needs_verification: boolean;
  stability_days: number | null;
  evidence_days: number;
  assessment_available: boolean;
  curve_preliminary: boolean;
  next_review_at: string | null;
  target_details: { id: string; title: string; verified: boolean; strength: number | null }[];
  recent_attempts: { at: string; correct: boolean; kind: string; target_id: string }[];
  curve: { days: number; value: number }[];
  strength: number;
  state: KpMemoryState;
  last_reviewed_days_ago: number | null;
  days_overdue: number;
  forecast?: MasteryForecast | null;
}

export interface MasteryCounts {
  solid: number;
  due: number;
  /** debt: overdue appointments; the review CTA's only source */
  fading: number;
}

export interface DueTodayOutline {
  outline_id: string;
  title: string;
  plan_id: string | null;
  count: number;
}

export interface MasteryOverview {
  overall_strength: number;
  assessment_available: boolean;
  delta_week_pp: number | null;
  total_kps: number;
  active_outlines: number;
  unstarted_count: number;
  review_round_size: number;
  counts: MasteryCounts;
  due_today_by_outline: DueTodayOutline[];
  updated_at: string;
}

export interface RetentionPoint {
  week_label: string;
  value: number;
}

export interface RetentionTrend {
  points: RetentionPoint[];
  current: number | null;
  delta_month_pp: number | null;
}

export interface MasteryMilestone {
  icon: string;
  title: string;
  desc: string;
}

export interface MasteryDashboard {
  daily_learning: {
    status: "not_started" | "in_progress" | "completed" | "unavailable";
    remaining_questions: number;
  };
  goals: GoalMastery[];
  overview: MasteryOverview;
  kps: KpMastery[];
  retention: RetentionTrend;
  milestones: MasteryMilestone[];
}
