import type {
  GoalTurn,
  GuidedBundle,
  GuidedFileDetail,
  LearningPreferences,
} from "@/types/guidedOutline";
import api from "./api";
import { isHTTPError } from "ky";
export interface EditKp {
  id: string;
  title: string;
  description: string;
  question_context: Record<string, unknown>;
}
export interface EditChapter {
  title: string;
  description: string;
  knowledge_points: EditKp[];
}
export interface EditMessage {
  id: string;
  role: "user" | "ai";
  content: string;
  chapters?: EditChapter[];
  card?: string;
  snapshot?: {
    depth_type?: string;
    depth_options?: { depth_type: string; label: string }[];
    daily_minutes?: number;
    preferences?: unknown;
  };
}
export interface OutlineEditBundle {
  conversation: GuidedBundle;
  outline_id: string;
  domain: string;
  base_revision: number;
  outline_revision: number;
  revision: number;
  chat_pending: boolean;
  turn?: GoalTurn | null;
  chapters: EditChapter[];
  history: EditMessage[];
  messages: EditMessage[];
  changes: Record<"added" | "removed" | "restored" | "modified", string[]>;
  cancelled_reservations: string[];
  removed_kps: EditKp[];
}
const path = (id: string) => `outlines/${id}/knowledge-points/edit`;
export const getOutlineEdit = (id: string) => api.get(path(id)).json<OutlineEditBundle>();
export const sendOutlineEdit = (
  id: string,
  revision: number,
  message: string,
  requestId?: string,
) =>
  api
    .post(`${path(id)}/chat`, {
      json: { revision, message, request_id: requestId },
      timeout: 300000,
      // 401 刷新凭证后可重试; 网络断开时先查询结果, 避免重复提交已落库的消息。
      retry: { shouldRetry: ({ error }) => isHTTPError(error) && error.response.status === 401 },
    })
    .json<OutlineEditBundle>();
export const retryOutlineEdit = (id: string, messageId: string) =>
  api
    .post(`${path(id)}/retry-chat`, {
      json: { message_id: messageId },
      timeout: 300000,
      retry: 0,
    })
    .json<OutlineEditBundle>();
export const saveOutlineSettings = (
  id: string,
  revision: number,
  settings: {
    daily_minutes?: number;
    preferences?: LearningPreferences;
  },
) =>
  api
    .patch(`${path(id)}/settings`, { json: { revision, ...settings }, retry: 0 })
    .json<OutlineEditBundle>();
export const saveOutlineEdit = (id: string, revision: number, base_revision: number) =>
  api.post(`${path(id)}/commit`, { json: { revision, base_revision } }).json<OutlineEditBundle>();
export const discardOutlineEdit = (id: string, revision: number, base_revision: number) =>
  api.post(`${path(id)}/discard`, { json: { revision, base_revision } }).json<OutlineEditBundle>();
export const restoreOutlineKp = (id: string, revision: number, kp_id: string) =>
  api.post(`${path(id)}/restore`, { json: { revision, kp_id } }).json<OutlineEditBundle>();

export async function getOutlineEditActivity(id: string): Promise<string | null> {
  return (await api.get(`${path(id)}/agent-activity`).json<{ activity: string | null }>()).activity;
}
export const getOutlineMaterial = (id: string, fileId: string) =>
  api.get(`${path(id)}/materials/${fileId}`).json<GuidedFileDetail>();
