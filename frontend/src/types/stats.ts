import type { QuestionAnswer } from "./session";
import type { QuestionContent } from "./session";

export interface StreakInfo {
  current: number;
  longest: number;
}

export interface CheckInCalendar {
  today: string;
  timezone: string;
  checked_dates: string[];
  current_streak: number;
}

export interface DashboardStats {
  streak: StreakInfo;
  total_answers: number;
  total_correct_rate: number;
  overall_mastery: number;
  today_completed_count: number;
  /** 今日目标题数（各活跃计划 N 之和）— 首页 KPI 分母 */
  today_target_questions: number;
  active_outlines_count: number;
}

export interface HistoryItem {
  response_id: string;
  question_id: string;
  kp_id: string;
  kp_title: string;
  outline_id: string;
  outline_domain: string;
  question_type: string;
  question_content: QuestionContent;
  user_answer: QuestionAnswer | null;
  standard_answer: QuestionAnswer;
  final_verdict: string;
  mastery_score: number | null;
  learning_result: {
    stage: string;
    stage_label: string;
    kind: string;
    assisted: boolean;
    eligible_retest: boolean;
    next_review_at: string | null;
  } | null;
  ai_grading: {
    correct?: boolean;
    explanation?: string;
  } | null;
  is_give_up: boolean;
  is_bookmarked: boolean;
  answered_at: string;
  dispute_messages: { role: string; content: string }[];
}

export interface HistoryListResponse {
  items: HistoryItem[];
  total: number;
  offset: number;
  limit: number;
}
