import api from "./api";
import type { DailyQueueResponse, Plan, PlanSummary, ReduceResponse } from "@/types/plan";

export async function listPlans(): Promise<PlanSummary[]> {
  return api.get("plans").json<PlanSummary[]>();
}

export async function getPlanForOutline(outlineId: string): Promise<Plan | null> {
  return api.get(`plans/outline/${outlineId}`).json<Plan | null>();
}

export async function updatePlan(
  planId: string,
  params: { total_questions?: number; status?: string; auto_adjust_enabled?: boolean },
): Promise<Plan> {
  return api.put(`plans/${planId}`, { json: params }).json<Plan>();
}

export async function getDailyQueue(planId: string): Promise<DailyQueueResponse> {
  return api.get(`plans/${planId}/daily-queue`).json<DailyQueueResponse>();
}

export async function reduceQueue(planId: string, reduceBy: number = 3): Promise<ReduceResponse> {
  return api
    .post(`plans/${planId}/reduce`, { json: { reduce_by: reduceBy } })
    .json<ReduceResponse>();
}
