import { createUuid } from "@/utils/uuid";
import api from "./api";

// --- Types ---

export type ReservationStatus = "pending" | "generating" | "ready" | "failed" | "cancelled";

export interface Reservation {
  audio_ready?: boolean;
  visual_status?: string;
  visual_progress?: string | null;
  daily_schedule_id?: string | null;
  id: string;
  kp_id: string;
  kp_title: string;
  /** 多知识点预定: 全量列表 (单数字段保留为主知识点) */
  kp_ids?: string[];
  kp_titles?: string[];
  outline_id: string;
  scheduled_at: string;
  start_generation_at: string;
  duration_minutes: number;
  status: ReservationStatus;
  requirements: string | null;
  presentation_mode?: "audio" | "illustrated";
  lesson_id: string | null;
  fail_reason: string | null;
  created_at: string;
  /** from-session 预约: AI 自动选点的一句中文理由 */
  selection_reason?: string | null;
}

export interface CreateReservationInput {
  request_id?: string;
  /** 全部知识点 (同一目标下 ≤3 个, 首个为主知识点) */
  kp_ids: string[];
  outline_id: string;
  scheduled_at: string; // ISO 8601
  duration_minutes: number;
  requirements?: string;
  presentation_mode?: "audio" | "illustrated";
}

export interface CreateReservationFromSessionInput {
  request_id?: string;
  session_id: string;
  scheduled_at: string; // ISO 8601
  duration_minutes: number;
  requirements?: string;
  presentation_mode?: "audio" | "illustrated";
}

// --- API Functions ---

export async function createReservation(input: CreateReservationInput): Promise<Reservation> {
  return api
    .post("lesson-reservations", { json: { request_id: createUuid(), ...input } })
    .json<Reservation>();
}

/**
 * 从今日小结预约巩固课堂: 知识点由后端 AI 依据本次学习情况自动挑选,
 * 用户不选 KP。响应附带 selection_reason (AI 选点理由, 回退时为空)。
 */
export async function createReservationFromSession(
  input: CreateReservationFromSessionInput,
): Promise<Reservation> {
  return api
    .post("lesson-reservations/from-session", {
      json: { request_id: createUuid(), ...input },
    })
    .json<Reservation>();
}

export async function listReservations(): Promise<Reservation[]> {
  const resp = await api
    .get("lesson-reservations", { searchParams: { include_cancelled: true } })
    .json<{ reservations: Reservation[] }>();
  return resp.reservations;
}

export async function cancelReservation(reservationId: string): Promise<void> {
  await api.delete(`lesson-reservations/${reservationId}`);
}

// --- Helpers ---

/** 课堂时长选项 (分钟)。 */
export const DURATION_OPTIONS = [5, 10, 15];

/** 与后端预约/备课启动规则一致：轻松听20分钟，画着讲按课时三倍预留。 */
export function reservationLeadMinutes(
  durationMinutes: number,
  presentationMode: "audio" | "illustrated",
): number {
  return presentationMode === "illustrated" ? Math.max(20, durationMinutes * 3) : 20;
}

/**
 * 将收听时间格式化为友好的中文展示: 今天 18:30 / 明天 08:00 / 9月3日 20:00。
 * 使用设备本地时区。
 */
export function formatReservationTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";

  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  const time = `${hh}:${mm}`;

  const now = new Date();
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const startOfTarget = new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const dayDiff = Math.round((startOfTarget - startOfToday) / 86400000);

  if (dayDiff === 0) return `今天 ${time}`;
  if (dayDiff === 1) return `明天 ${time}`;
  return `${d.getMonth() + 1}月${d.getDate()}日 ${time}`;
}

/** 时长标签: "15 分钟"。 */
export function formatDuration(minutes: number): string {
  return `${minutes} 分钟`;
}
