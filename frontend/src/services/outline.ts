import api from "./api";

import type { Outline, OutlineSummary } from "@/types/outline";

// 学习目标创建统一走 AI 引导式 (见 ./guidedOutline);
// 本文件只保留学习目标的读取与生命周期接口。

// --- Read ---

interface OutlineListResponse {
  outlines: OutlineSummary[];
}

export async function listOutlines(): Promise<OutlineSummary[]> {
  const res = await api.get("outlines").json<OutlineListResponse>();
  return res.outlines;
}

export async function getOutline(id: string): Promise<Outline> {
  return api.get(`outlines/${id}`).json<Outline>();
}

export interface WeakKp {
  outline_id: string;
  outline_domain: string;
  kp_id: string;
  kp_title: string;
  kp_description: string;
}

export async function getWeakKp(): Promise<WeakKp | null> {
  return api.get("outlines/weak-kp").json<WeakKp | null>();
}

// --- Lifecycle ---

export async function deleteOutline(id: string): Promise<void> {
  await api.delete(`outlines/${id}`);
}

/** 目标级设置: 学习模式 (首页配置面板 / 引导创建共用语义) */
export async function updateOutlineLearningMode(
  id: string,
  mode: "question_first" | "knowledge_first",
): Promise<Outline> {
  return api.put(`outlines/${id}`, { json: { learning_mode: mode } }).json<Outline>();
}

export interface LearningSummaryItem {
  kp_id: string;
  title: string;
  chapter_index: number;
  chapter_title: string | null;
  summary: string | null;
  status: "empty" | "processing" | "ready" | "failed";
  updating: boolean;
  record_updated_at: string | null;
}

export interface OutlineLearningSummary {
  outline_id: string;
  domain: string;
  items: LearningSummaryItem[];
}

export function getLearningSummaries(id: string): Promise<OutlineLearningSummary> {
  return api.get(`outlines/${id}/learning-summaries`).json<OutlineLearningSummary>();
}
