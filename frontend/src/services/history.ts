import api from "./api";
import type { HistoryItem, HistoryListResponse } from "@/types/stats";

export async function listHistory(params?: {
  session_id?: string;
  outline_id?: string;
  kp_id?: string;
  question_type?: string;
  verdict?: string;
  is_bookmarked?: boolean;
  date_from?: string;
  date_to?: string;
  keyword?: string;
  sort_by?: string;
  sort_desc?: boolean;
  offset?: number;
  limit?: number;
}): Promise<HistoryListResponse> {
  return api
    .get("history", { searchParams: params as Record<string, string | number> })
    .json<HistoryListResponse>();
}

export async function getHistoryDetail(responseId: string): Promise<HistoryItem> {
  return api.get(`history/${responseId}`).json<HistoryItem>();
}

export async function toggleBookmark(questionId: string): Promise<{ is_bookmarked: boolean }> {
  return api.post(`history/${questionId}/bookmark`).json();
}
