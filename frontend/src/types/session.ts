import type { MascotId } from "./mascot";
import type { GradingResult, Dispute } from "./grading";

export interface SessionCard {
  index: number;
  question: Question;
  grading: GradingResult | null;
  user_answer: QuestionAnswer | null;
  dispute?: Dispute | null;
  collapsed?: boolean;
  explanationExpanded?: boolean;
}

export interface SessionCards {
  session: Session;
  cards: SessionCard[];
}

export type SessionStatus = "in_progress" | "completed" | "expired";
export type SessionType = "normal" | "practice" | "error_review" | "review";
export type QuestionType =
  | "choice_single"
  | "true_false"
  | "sequence"
  | "locate_correct"
  | "classification";
export type QuestionAnswer = string | string[] | Record<string, string>;
export interface QuestionItem {
  id: string;
  text: string;
}

export interface SessionOverview {
  new_count: number;
  review_count: number;
  estimated_minutes: number;
  /** review sessions only: debt total at creation (settlement reconciliation) */
  pool_total?: number | null;
}

export interface Session {
  id: string;
  plan_id: string | null;
  user_id: string;
  started_at: string;
  ended_at: string | null;
  completed_count: number;
  status: SessionStatus;
  type: SessionType;
  total_questions: number;
  current_index: number;
  overview: SessionOverview | null;
  summary_status: string | null;
  created_at: string;
  updated_at: string;
}

export interface ChoiceOption {
  label: string;
  text: string;
}

export interface QuestionContent {
  stem: string;
  dialogue?: {
    participants: { id: MascotId; name: string }[];
    messages: { speaker: MascotId; text: string }[];
  } | null;
  options?: ChoiceOption[];
  items?: QuestionItem[];
  segments?: QuestionItem[];
  corrections?: QuestionItem[];
  categories?: QuestionItem[];
}

export interface Question {
  question_id: string;
  kp_id: string;
  kp_title: string;
  kp_domain?: string | null;
  target_title?: string | null;
  type: QuestionType;
  content: QuestionContent;
  question_index: number;
  total_questions: number;
  /** 知识优先模式 (outlines.learning_mode) 下 new/relearn 题与清欠题先展示知识卡面。
   *  旧后端不带该字段 → undefined → 题面先行 (零回归)。 */
  show_card_first?: boolean;
}

/**
 * 轮询下一题时后台仍在生成的 pending 响应。
 * 携带生成中的上下文 (KP 标题 / 进度) 供加载骨架屏展示; 字段均可能缺失 (旧后端)。
 */
export interface PollPending {
  status: "pending";
  kp_id?: string | null;
  kp_title?: string | null;
  kp_domain?: string | null;
  target_title?: string | null;
  question_index?: number | null;
  total_questions?: number | null;
}

export interface SessionSummary {
  total_answered: number;
  correct_count: number;
  correct_rate: number;
  avg_mastery_score: number | null;
  mastered_kps: string[];
  weak_kps: string[];
}

// --- AI 小结 (Session Summary) types ---

export type SummaryStatus = "pending" | "generating" | "ready" | "failed";

/**
 * 固定槽位 AI 短评。新版 summary_content 为该结构的 JSON 字符串;
 * 旧数据为 Markdown 文本 (parseSummarySlots 返回 null 时按 Markdown 兜底渲染)。
 */
export interface SummarySlots {
  /** 一句总评 (<=40 字) */
  overall: string;
  /** 亮点 (<=30 字), "" = 槽位缺失 */
  highlight: string;
  /** 建议 (<=30 字), "" = 槽位缺失 */
  suggestion: string;
}

export interface QuestionDetail {
  question_id: string;
  kp_title: string;
  stem: string;
  user_answer: string;
  correct_answer: string;
  is_correct: boolean;
  mastery_score: number | null;
  learning_result: {
    stage: string;
    stage_label: string;
    kind: string;
    assisted: boolean;
    eligible_retest: boolean;
    next_review_at: string | null;
  } | null;
  answer_duration_seconds: number | null;
}

export interface SessionDetailSummary {
  outline_id: string | null;
  unanswered_count: number;
  total_answered: number;
  correct_count: number;
  correct_rate: number;
  avg_mastery_score: number | null;
  mastered_kps: string[];
  weak_kps: string[];
  question_details: QuestionDetail[];
  // AI summary: content/generated_at are set only when status is "ready"
  summary_status: SummaryStatus;
  summary_content: string | null;
  summary_generated_at: string | null;
  session_type: SessionType;
  /** review sessions: debt recomputed at settlement (>0 shows continue-clearing) */
  review_pool_remaining: number | null;
}

export interface SummaryPollResult {
  status: SummaryStatus;
  content: string | null;
  generated_at: string | null;
}

export interface SummaryGenerateResult {
  status: string;
}
