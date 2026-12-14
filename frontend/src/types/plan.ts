export type PlanStatus = "active" | "paused" | "completed" | "archived";
export type ReviewScheduleStatus = "pending" | "completed" | "frozen";

export interface QuestionStrategy {
  difficulty_progression: string;
  depth_requirements: string;
  coherence_requirements: string;
  full_text: string;
}

export interface Plan {
  id: string;
  outline_id: string;
  user_id: string;
  daily_minutes: number;
  total_questions: number;
  initial_question_count?: number | null;
  /** 今日目标题数（每天首会话按上次配速冻结）；未冻结为 null */
  daily_target_questions?: number | null;
  daily_target_date?: string | null;
  question_strategy: QuestionStrategy;
  estimated_completion_date: string | null;
  status: PlanStatus;
  new_review_ratio: { new: number; review: number };
  auto_adjust_enabled: boolean;
  created_at: string;
  updated_at: string;
}

export interface PlanGenerateResponse {
  plan: Plan;
  message: string;
}

export interface PlanSummary {
  id: string;
  outline_id: string;
  daily_minutes: number;
  total_questions: number;
  status: PlanStatus;
  estimated_completion_date: string | null;
  auto_adjust_enabled: boolean;
  created_at: string;
  updated_at: string;
}

export interface UserSettings {
  daily_minutes: number;
  voice_speed: number;
  voice_auto_play: boolean;
  active_outline_id: string | null;
}

// Plan execution types

export interface DailyQueueItem {
  kp_id: string;
  title: string;
  mastery_tag: string;
  chapter_index: number;
  /** 新学 = 从未学过（无复习排期）；false = 复习（含到期/错题重练/薄弱补位） */
  is_new: boolean;
}

export interface DailyQueueResponse {
  queue: DailyQueueItem[];
  total: number;
  /** 今日剩余时间预算（分钟）— 首页「剩余」tile；保底债不计入时间，预算耗尽时为 0 */
  remaining_minutes?: number;
  /** 本队列（今日剩余目标）按当日配速的预计时长（分钟）— 首页「预计」tile */
  estimated_minutes?: number;
}

export interface ReduceResponse {
  original_total: number;
  new_total: number;
  cut_count: number;
  cut_kp_ids: string[];
}
