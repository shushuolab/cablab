import api from "./api";
export interface LessonScheduleSettings {
  local_time: string;
  timezone: string;
  duration_minutes: number;
  requirements: string;
  presentation_mode?: "audio" | "illustrated";
  enabled: boolean;
}
export interface LessonSchedule extends LessonScheduleSettings {
  id: string;
  outline_id: string;
  domain: string;
  next_scheduled_at: string;
  last_result: string | null;
  target_active: boolean;
}

// 存量每日预约仍可同步提醒，点击提醒时可以打开课堂。
export async function listLessonSchedules(): Promise<LessonSchedule[]> {
  return (await api.get("lesson-schedules").json<{ schedules: LessonSchedule[] }>()).schedules;
}

export const getDailyLessonResult = (outlineId: string) =>
  api
    .get(`lesson-schedules/${outlineId}/today`)
    .json<{ status: string; lesson_id: string | null; message: string | null }>();
