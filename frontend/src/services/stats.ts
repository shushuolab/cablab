import api from "./api";
import type { CheckInCalendar, DashboardStats } from "@/types/stats";
import type { TodayStats } from "@/types/home";

export async function getDashboardStats(): Promise<DashboardStats> {
  return api.get("stats/dashboard").json<DashboardStats>();
}

export async function getCheckInCalendar(signal?: AbortSignal): Promise<CheckInCalendar> {
  return api.get("stats/check-ins", { signal }).json<CheckInCalendar>();
}

export async function getPlanTodayStats(planId: string): Promise<TodayStats> {
  return api.get(`stats/plans/${planId}/today`).json<TodayStats>();
}
