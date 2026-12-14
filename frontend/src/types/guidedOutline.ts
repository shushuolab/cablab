/**
 * AI 引导式创建学习目标 — 类型定义(镜像 backend/app/schemas/guided_outline.py)。
 *
 * 卡片内容永远渲染自草稿当前状态(GuidedDraft),消息上的 meta.card 只决定
 * 卡片在时间线中的锚点位置。
 */

import type { DepthOption, DepthType, LearningMode } from "@/types/outline";

export type GuidedCardType =
  | "depth_pick"
  | "outline"
  | "time_pick"
  | "question_count_pick"
  | "confirm"
  | "files";

export type GuidedDraftStatus = "active" | "committed" | "abandoned";

export type GuidedGenerationStatus =
  | "idle"
  | "awaiting_confirmation"
  | "generating"
  | "revising"
  | "completed"
  | "failed";

export type GuidedKpStatus = "pending" | "queued" | "processing" | "completed" | "failed";

export type GuidedFileStatus = "parsing" | "digesting" | "ready" | "failed";

export type GuidedStage = "topic" | "depth" | "outline" | "minutes" | "confirm" | "done";

export interface LearningPreferences {
  style_tags: string[];
  style_note: string | null;
  general_notes: string[];
}

export interface GuidedDraftKp {
  id: string;
  title: string;
  description: string;
  order_index: number;
  user_note: string | null;
}

export interface GuidedDraftChapter {
  index: number;
  title: string;
  description: string;
  kp_status: GuidedKpStatus;
  kp_error: string | null;
  knowledge_points: GuidedDraftKp[];
}

/** 文件素材摘要(卡片行渲染; 完整消化内容走详情端点) */
export interface GuidedDraftFile {
  id: string;
  filename: string;
  file_type: string;
  size_bytes: number;
  status: GuidedFileStatus;
  error_message: string | null;
  digest_summary: string | null;
  user_note: string | null;
  char_count: number;
  truncated: boolean;
  created_at: string;
}

export interface GuidedFileSection {
  index: number;
  label: string;
}

/** 文件素材详情(底部弹层数据源) */
export interface GuidedFileDetail {
  id: string;
  filename: string;
  file_type: string;
  size_bytes: number;
  status: GuidedFileStatus;
  error_message: string | null;
  digest: string | null;
  digest_summary: string | null;
  user_note: string | null;
  char_count: number;
  truncated: boolean;
  sections: GuidedFileSection[];
  created_at: string;
}

export interface GuidedDraft {
  id: string;
  status: GuidedDraftStatus;
  stage: GuidedStage;
  domain: string | null;
  depth_type: DepthType | null;
  recommended_depth: DepthType | null;
  depth_options: DepthOption[] | null;
  depth_options_status: "none" | "generating" | "ready" | "failed";
  chapters: GuidedDraftChapter[] | null;
  generation_status: GuidedGenerationStatus;
  revision: number;
  daily_minutes: number | null;
  initial_question_count?: number | null;
  first_question_preview?: { recommended: number; maximum: number } | null;
  preferences: LearningPreferences;
  preferences_acknowledged: boolean;
  /** 学习顺序，可由对话或确认页设置。 */
  learning_mode?: LearningMode;
  files: GuidedDraftFile[];
  committed_outline_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface GuidedEditSummary {
  changes: Record<"added" | "removed" | "restored" | "modified", string[]>;
  cancelled_reservations: string[];
}

export interface GuidedMessage {
  id: string;
  seq: number;
  role: "user" | "ai";
  content: string;
  meta: {
    attachment_ids?: string[];
    card?: GuidedCardType;
    readonly?: boolean;
    purpose?: "create" | "edit";
    draft_snapshot?: GuidedDraft;
  } | null;
  created_at: string;
}

export interface GuidedBundle {
  draft: GuidedDraft;
  messages: GuidedMessage[];
  turn?: GoalTurn | null;
}

export interface GoalTurn {
  message_id: string;
  status: "running" | "succeeded" | "failed";
}
