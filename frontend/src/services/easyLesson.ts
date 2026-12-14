import { createUuid } from "@/utils/uuid";
import api from "./api";
import type { TimedSentence } from "@/utils/speechTimeline";

export const LESSON_PREPARATION_STOPPED_EVENT = "cablab-lesson-preparation-stopped";

export const LESSON_COMPLETED_EVENT = "cablab-lesson-completed";

// --- Types ---

export interface PrepareLessonResponse {
  lesson_id: string;
  status: string;
}

export interface ReadyLesson {
  kp_id: string;
  lesson_id: string;
  kp_title?: string;
  /** 多知识点课堂: 全量列表 (单数字段保留为主知识点) */
  kp_ids?: string[];
  kp_titles?: string[];
  listened: boolean;
}

export interface ReservationSummary {
  presentation_mode?: "audio" | "illustrated";
  audio_ready?: boolean;
  visual_status?: string;
  visual_progress?: string | null;
  id: string;
  kp_id: string;
  kp_title: string;
  /** 多知识点预定: 全量列表 (单数字段保留为主知识点) */
  kp_ids?: string[];
  kp_titles?: string[];
  scheduled_at: string;
  duration_minutes: number;
  status: "pending" | "generating" | "ready" | "failed" | "cancelled";
  lesson_id: string | null;
  fail_reason: string | null;
  requirements: string | null;
}

export interface LessonStatus {
  status: "idle" | "preparing" | "ready";
  preparing_lesson_id: string | null;
  preparing_kp_ids: string[];
  preparing_progress: number | null;
  preparing_stage: string | null;
  preparing_message: string | null;
  preparing_sections_finalized: number;
  preparing_total_sections: number | null;
  preparing_audio_size: number;
  today_ready_kp_ids: string[];
  today_ready_lessons: ReadyLesson[];
  reservations: ReservationSummary[];
}

export interface LessonDetail {
  presentation_mode?: "audio" | "illustrated";
  audio_ready?: boolean;
  visual_status?: string;
  visual_revision?: string | null;
  visual_error?: string | null;
  visual_progress?: string | null;
  id: string;
  kp_id: string;
  kp_title: string;
  /** 多知识点课堂: 全量列表 (单数字段保留为主知识点) */
  kp_ids?: string[];
  kp_titles?: string[];
  outline_domain: string;
  outline_id: string;
  status: string;
  script_text: string | null;
  word_count: number | null;
  duration_seconds: number | null;
  lesson_date: string;
  /** 首次听完时间 (ISO 8601); 未听完为 null */
  listened_at?: string | null;
  sections_finalized: number;
  total_sections: number | null;
  audio_size_bytes: number;
}

/** 听过列表单项 (已完整听完的课堂) */
export interface ListenedLessonItem {
  lesson_id: string;
  kp_id: string;
  kp_title: string;
  /** 多知识点课堂: 全量列表 (单数字段保留为主知识点) */
  kp_ids?: string[];
  kp_titles?: string[];
  duration_seconds: number | null;
  /** 首次听完时间 (ISO 8601) */
  listened_at: string | null;
  audio_completed_at?: string | null;
  playback_started_at?: string | null;
  lesson_date: string;
}

export interface LibraryLessonItem extends Omit<ListenedLessonItem, "lesson_id"> {
  presentation_mode?: "audio" | "illustrated";
  audio_ready?: boolean;
  visual_status?: string;
  id: string;
  lesson_id: string | null;
  status: "ready" | "failed";
  created_at: string;
}

export interface LibraryLessonsResponse {
  items: LibraryLessonItem[];
  total: number;
  offset: number;
  limit: number;
}

export interface ListenedLessonsResponse {
  items: ListenedLessonItem[];
  total: number;
  offset: number;
  limit: number;
}

export interface AudioCheckResponse {
  is_complete: boolean;
  audio_size_bytes: number;
  sections_finalized: number;
  total_sections: number | null;
  /** 已落库的时间轴 beat 数 (流式播放的增量拉取信号); 旧后端无此字段 */
  timeline_beats?: number;
}

/** 播放时间轴单句 (全局秒, 句级时间戳) */
export type TimelineSentence = TimedSentence;

/** 播放时间轴单段 (一次 TTS 合成的口语段落; sentences 为空时退化段落级高亮) */
export interface TimelineBeat {
  text: string;
  start: number;
  end: number;
  sentences: TimelineSentence[];
}

export interface LessonTimelineResponse {
  version: number;
  /** after_beat 之后的增量切片 */
  beats: TimelineBeat[];
  total_beats: number;
  is_complete: boolean;
}

// --- API Functions ---

/**
 * 启动实时课堂准备。支持多知识点合并课堂 (同一目标下 ≤10 个,
 * 首个为主知识点); 后端按 ANY-OVERLAP 幂等复用当日已有课堂。
 */
export async function startPreparation(
  kpIds: string[],
  outlineId: string,
  settings: {
    request_id?: string;
    duration_minutes: number;
    requirements: string;
  } = {
    duration_minutes: 5,
    requirements: "",
  },
): Promise<PrepareLessonResponse> {
  return api
    .post("easy-lessons/prepare", {
      json: { kp_ids: kpIds, outline_id: outlineId, request_id: createUuid(), ...settings },
    })
    .json<PrepareLessonResponse>();
}

export async function getLessonStatus(): Promise<LessonStatus> {
  return api.get("easy-lessons/status").json<LessonStatus>();
}

export async function getLessonDetail(lessonId: string): Promise<LessonDetail> {
  return api.get(`easy-lessons/${lessonId}`).json<LessonDetail>();
}

/** 分页查询已听完的课堂 (听过列表, 按首次听完时间倒序)。 */
export async function getListenedLessons(offset = 0, limit = 20): Promise<ListenedLessonsResponse> {
  return api
    .get("easy-lessons/listened", { searchParams: { offset, limit } })
    .json<ListenedLessonsResponse>();
}

export interface LessonCompleteInfo {
  /** 播放区间覆盖率 (0-1), 仅用于服务端审计日志 */
  covered_ratio?: number;
  covered_seconds?: number;
  duration_seconds?: number;
}

/**
 * 上报课堂"听完"(覆盖率达标)。幂等: 后端首次写入 listened_at 并保存学习记录,
 * 重复调用返回 already=true, 不会重复奖励。
 */
export async function reportLessonCompleted(
  lessonId: string,
  info: LessonCompleteInfo,
): Promise<void> {
  await api.post(`easy-lessons/${lessonId}/complete`, { json: info });
  window.dispatchEvent(new CustomEvent(LESSON_COMPLETED_EVENT, { detail: { lessonId } }));
}

export async function getAudioCheck(lessonId: string): Promise<AudioCheckResponse> {
  return api.get(`easy-lessons/${lessonId}/audio-check`).json<AudioCheckResponse>();
}

/**
 * 获取播放时间轴 (同步文稿高亮)。完整播放一次性取全量;
 * 流式播放在 audio-check 的 timeline_beats 增长时用 afterBeat 拉增量。
 * 旧课堂无时间轴时 beats 为空数组 (调用方回落静态文稿)。
 */
export async function getLessonTimeline(
  lessonId: string,
  afterBeat = 0,
): Promise<LessonTimelineResponse> {
  return api
    .get(`easy-lessons/${lessonId}/timeline`, { searchParams: { after_beat: afterBeat } })
    .json<LessonTimelineResponse>();
}

export async function getLibraryLessons(offset = 0, limit = 20): Promise<LibraryLessonsResponse> {
  return api
    .get("easy-lessons/library", { searchParams: { offset, limit, include_failed: true } })
    .json();
}
export async function markPlaybackStarted(lessonId: string): Promise<void> {
  await api.post(`easy-lessons/${lessonId}/playback-started`);
}

export async function stopLessonPreparation(
  lessonId: string,
  reservationId?: string,
): Promise<{ status: string; reservation_ids: string[]; lesson_ids: string[] }> {
  const result = await api
    .post(`easy-lessons/${lessonId}/stop`, {
      json: reservationId ? { reservation_id: reservationId } : undefined,
    })
    .json<{ status: string; reservation_ids: string[]; lesson_ids: string[] }>();
  window.dispatchEvent(new Event(LESSON_PREPARATION_STOPPED_EVENT));
  return result;
}
