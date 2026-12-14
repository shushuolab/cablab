/** Depth tier slug — AI-generated per topic (3-6 tiers), no fixed enum. */
export type DepthType = string;

export type OutlineStatus = "active" | "paused" | "archived";

export type MasteryTag = "mastered" | "partial" | "unknown";

export type ChapterGenerationStatus = "pending" | "processing" | "completed" | "failed";

export interface Chapter {
  title: string;
  description: string;
  children: string[];
}

export interface ChapterGenerationStatusItem {
  chapter_index: number;
  status: ChapterGenerationStatus;
  error_message?: string | null;
}

export interface QuestionContext {
  core_concepts: string[];
  key_terms: string[];
  common_misconceptions: string[];
  recommended_question_types: string[];
}

export interface KnowledgePoint {
  id: string;
  outline_id: string;
  chapter_index: number;
  title: string;
  description: string;
  mastery_tag: MasteryTag;
  question_context: QuestionContext;
  order_index: number;
  has_answer_records: boolean;
}

/** 学习模式: 先练后学(默认) / 先学后练 (知识优先: new/relearn 与清欠题卡面先行) */
export type LearningMode = "question_first" | "knowledge_first";

export interface Outline {
  id: string;
  user_id: string;
  domain: string;
  depth_type: DepthType;
  /** Human-readable label of the chosen tier (server-resolved); null for legacy rows */
  depth_label?: string | null;
  chapters_json: Chapter[];
  status: OutlineStatus;
  is_locked: boolean;
  /** 旧缓存可能缺字段 → 渲染兜底 question_first */
  learning_mode?: LearningMode;
  knowledge_points: KnowledgePoint[];
  chapter_generation_status: ChapterGenerationStatusItem[];
  created_at: string;
  updated_at: string;
}

export interface DepthOption {
  depth_type: DepthType;
  label: string;
  description: string;
  estimated_duration: string;
}

export interface OutlineSummary {
  id: string;
  domain: string;
  depth_type: DepthType;
  /** Human-readable label of the chosen tier; optional for stale cached payloads */
  depth_label?: string | null;
  status: OutlineStatus;
  is_locked: boolean;
  learning_mode?: LearningMode;
  kp_stats: {
    total: number;
    mastered: number;
    partial: number;
    unknown: number;
    /** KPs with at least one graded answer; optional for stale cached payloads */
    answered?: number;
  };
  created_at: string;
  updated_at: string;
}
