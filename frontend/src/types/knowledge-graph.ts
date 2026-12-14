export interface KPNodeStats {
  total_answered: number;
  correct_rate: number;
  latest_mastery: number | null;
  last_answered: string | null;
}

export interface KPGraphNode {
  id: string;
  title: string;
  description: string;
  mastery_tag: "mastered" | "partial" | "unknown";
  chapter_index: number;
  order_index: number;
  stats: KPNodeStats | null;
}

export interface ChapterGroup {
  index: number;
  title: string;
  description: string;
  children: KPGraphNode[];
}

export interface KPStats {
  total: number;
  mastered: number;
  partial: number;
  unknown: number;
}

export interface KnowledgeGraph {
  outline_id: string;
  domain: string;
  depth_type: string;
  status: string;
  chapters: ChapterGroup[];
  kp_stats: KPStats;
}
