import api from "./api";

export interface LessonChatMessage {
  seq: number;
  role: "user" | "ai";
  content: string;
  position_seconds: number | null;
  quote: string | null;
  created_at: string;
  attachment_ids: string[] | null;
}
export interface LessonChatResult {
  messages: LessonChatMessage[];
}
export interface LessonChatTurn {
  message: string;
  position_seconds: number;
  request_id: string;
}
export function getLessonChat(lessonId: string) {
  return api.get(`easy-lessons/${lessonId}/chat`).json<LessonChatResult>();
}
export function sendLessonChat(lessonId: string, turn: LessonChatTurn) {
  return api.post(`easy-lessons/${lessonId}/chat`, { json: turn }).json<LessonChatResult>();
}
