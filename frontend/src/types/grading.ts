import type { QuestionAnswer } from "./session";
export type FinalVerdict =
  | "ai_correct"
  | "ai_incorrect"
  | "user_forced_correct"
  | "gave_up"
  | "pending";
export type ExplanationStatus = "ready" | "failed";

export interface GradingDetail {
  correct: boolean;
  explanation: string;
}

export interface GradingResult {
  response_id: string;
  question_id: string;
  final_verdict: FinalVerdict;
  is_correct: boolean;
  ai_grading: GradingDetail | null;
  standard_answer: QuestionAnswer;
  user_answer: QuestionAnswer | null;
  explanation_status: ExplanationStatus;
  mastery_score: number | null;
  learning_result: {
    stage: string;
    stage_label: string;
    kind: string;
    assisted: boolean;
    eligible_retest: boolean;
    next_review_at: string | null;
  } | null;
  is_bookmarked: boolean;
  current_index: number;
  total_questions: number;
  /** 会话是否已结束（答完队列 或 提前结算）— 跳小结页的权威信号 */
  session_completed?: boolean;
}

export interface DialogueMessage {
  attachment_ids?: string[] | null;
  role: "user" | "ai";
  content: string;
  timestamp: string;
  off_topic?: boolean;
}

export interface Dispute {
  id: string;
  response_id: string;
  dialogue: DialogueMessage[];
}
