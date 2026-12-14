import api from "./api";
import type { MascotId } from "@/types/mascot";

export type DebateSide = "pro" | "con";
export const DEBATE_ROUNDS = [3, 5, 7] as const;
export type DebateRoundCount = (typeof DEBATE_ROUNDS)[number];
export interface DebateScoreEvent {
  id: string;
  sequence: number;
  side: DebateSide | null;
  points: number;
}
export const OPPONENT_LEVELS = [
  { value: "beginner", label: "入门" },
  { value: "standard", label: "进阶" },
  { value: "expert", label: "高手" },
] as const;
export type OpponentLevel = (typeof OPPONENT_LEVELS)[number]["value"];
export interface DebateSource {
  title: string;
  url: string;
  fact: string;
}
export interface DebateTopic {
  suitable: boolean;
  reason: string;
  suggested_title?: string;
  title: string;
  context: string;
  context_label?: string;
  pro_position: string;
  con_position: string;
  boundaries: string[];
  kp_ids: string[];
  knowledge_points?: { id: string; title: string }[];
  facts: string[];
}
export interface DebateMessage {
  id: string;
  sequence: number;
  side: DebateSide;
  origin: "user" | "opponent" | "assist";
  content: string;
  judgment: {
    impact: number;
    reason: string;
    balance: number;
    evidence_message_ids: string[];
    verification: { verdict: string; findings: string; sources: DebateSource[] } | null;
  } | null;
}
export interface DebateSession {
  id: string;
  outline_id: string | null;
  goal_name: string;
  custom_title: string | null;
  round_limit: DebateRoundCount | null;
  round_number: number | null;
  scored_turns: number;
  score_events: DebateScoreEvent[];
  scores: Record<DebateSide, number>;
  status: "preparing" | "ready" | "active" | "finished" | "unsupported";
  phase: string;
  user_side: DebateSide | null;
  user_mascot: MascotId;
  opponent_mascot: MascotId;
  opponent_level: OpponentLevel;
  topic: DebateTopic | null;
  sources: DebateSource[];
  balance: number;
  match_point: DebateSide | null;
  winner: DebateSide | null;
  finish_reason: string | null;
  assists_remaining: number;
  error: string | null;
  recap: {
    key_argument: string;
    improvement: string;
    takeaway: string;
    learning_items: { kp_id: string; summary: string }[];
  } | null;
  messages: DebateMessage[];
  created_at: string;
}

export const sideLabel = (side: DebateSide) => (side === "pro" ? "正方" : "反方");
export type DebateCategory = "ongoing" | "finished";
export const listDebates = (category?: DebateCategory, offset = 0, limit = 20) =>
  api
    .get("debates", { searchParams: { ...(category ? { category } : {}), offset, limit } })
    .json<{ sessions: DebateSession[]; has_more: boolean }>();
export const deleteDebate = (id: string) => api.delete(`debates/${id}`);
export const getDebate = (id: string) => api.get(`debates/${id}`).json<DebateSession>();
export const createDebate = (
  outlineId: string,
  mascot: MascotId,
  requestId: string,
  customTitle?: string,
  roundLimit: DebateRoundCount = 5,
) =>
  api
    .post("debates", {
      json: {
        outline_id: outlineId,
        mascot,
        request_id: requestId,
        custom_title: customTitle,
        round_limit: roundLimit,
      },
    })
    .json<DebateSession>();
export const confirmDebateSetup = (id: string, context: string, boundaries: string[]) =>
  api.put(`debates/${id}/setup`, { json: { context, boundaries } }).json<DebateSession>();
export const startDebate = (id: string, side: DebateSide, opponentLevel: OpponentLevel) =>
  api
    .post(`debates/${id}/start`, { json: { side, opponent_level: opponentLevel } })
    .json<DebateSession>();
export const sendDebateMessage = (id: string, content: string, requestId: string) =>
  api
    .post(`debates/${id}/messages`, { json: { content, request_id: requestId } })
    .json<DebateSession>();
export const assistDebate = (id: string, requestId: string) =>
  api.post(`debates/${id}/assist`, { json: { request_id: requestId } }).json<DebateSession>();
export const retryDebate = (id: string) => api.post(`debates/${id}/retry`).json<DebateSession>();
export const concedeDebate = (id: string) =>
  api.post(`debates/${id}/concede`).json<DebateSession>();
export const getDebateMessages = (id: string, before?: number) =>
  api
    .get(`debates/${id}/messages`, { searchParams: before ? { before } : {} })
    .json<{ messages: DebateMessage[]; has_more: boolean }>();
