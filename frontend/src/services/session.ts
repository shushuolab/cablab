import { createUuid } from "@/utils/uuid";
import api from "./api";
import type {
  Session,
  SessionSummary,
  SessionDetailSummary,
  SummaryGenerateResult,
  SummaryPollResult,
  Question,
  PollPending,
  SessionCards,
} from "@/types/session";

/** 出题请求超时: Agent 路径 (联网检索后命题) 最坏可达 150s+, 与 nginx
 * proxy_read_timeout 300s 对齐 (同 guidedOutline.ts 的 AGENT_TURN_TIMEOUT)。
 * 60s 默认值会在后端仍在生成时误报超时。 */
const QUESTION_GEN_TIMEOUT = 300_000;
const cardSnapshotRequests = new Map<string, Promise<SessionCards>>();

export function getSessionCards(sessionId: string): Promise<SessionCards> {
  const existing = cardSnapshotRequests.get(sessionId);
  if (existing) return existing;
  const request = api
    .get(`sessions/${sessionId}/cards`)
    .json<SessionCards>()
    .finally(() => {
      if (cardSnapshotRequests.get(sessionId) === request) cardSnapshotRequests.delete(sessionId);
    });
  cardSnapshotRequests.set(sessionId, request);
  return request;
}

export async function navigateCard(sessionId: string, index: number): Promise<Session> {
  return api.post(`sessions/${sessionId}/navigate`, { json: { index } }).json<Session>();
}

export async function createSession(planId: string, type = "normal"): Promise<Session> {
  return api.post("sessions", { json: { plan_id: planId, type } }).json<Session>();
}

export async function createReviewSession(kpId?: string, outlineId?: string): Promise<Session> {
  return api
    .post("sessions/review", { json: { kp_id: kpId ?? null, outline_id: outlineId ?? null } })
    .json<Session>();
}

export async function getSession(sessionId: string): Promise<Session> {
  return api.get(`sessions/${sessionId}`).json<Session>();
}

export async function completeSession(sessionId: string): Promise<Session> {
  return api.post(`sessions/${sessionId}/complete`).json<Session>();
}

const regenerationRequests = new Map<string, string>();
export async function regenerateQuestion(sessionId: string, questionId: string): Promise<Question> {
  const key = `${sessionId}:${questionId}`;
  const requestId = regenerationRequests.get(key) ?? createUuid();
  regenerationRequests.set(key, requestId);
  const result = await api
    .post(`sessions/${sessionId}/regenerate-question`, {
      json: { question_id: questionId, request_id: requestId },
      timeout: QUESTION_GEN_TIMEOUT,
    })
    .json<Question>();
  regenerationRequests.delete(key);
  return result;
}

export async function pollNextQuestion(sessionId: string): Promise<Question | PollPending> {
  // poll 命中恢复分支时会在请求内同步生成, 超时同样放宽
  return api
    .get(`sessions/${sessionId}/next-question-poll`, { timeout: QUESTION_GEN_TIMEOUT })
    .json<Question | PollPending>();
}

export async function getSessionSummary(sessionId: string): Promise<SessionSummary> {
  return api.get(`sessions/${sessionId}/summary`).json<SessionSummary>();
}

export async function generateSummary(sessionId: string): Promise<SummaryGenerateResult> {
  return api.post(`sessions/${sessionId}/summary/generate`).json<SummaryGenerateResult>();
}

export async function pollSummaryStatus(sessionId: string): Promise<SummaryPollResult> {
  return api.get(`sessions/${sessionId}/summary/status`).json<SummaryPollResult>();
}

export async function getSessionDetailSummary(sessionId: string): Promise<SessionDetailSummary> {
  return api.get(`sessions/${sessionId}/summary/detail`).json<SessionDetailSummary>();
}

/** 知识卡面翻回题目面时重置 engagement 计时起点 (卡面学习时间不计入配速)。
 *  尽力而为: 调用方 fire-and-forget, 失败静默 (Phase 4 才有后端端点)。 */
export async function resetQuestionTimer(sessionId: string): Promise<void> {
  await api.post(`sessions/${sessionId}/reset-question-timer`).json<unknown>();
}

// 每道题的观察上报按序执行; 提交答案必须等待上报完成, 避免翻卡/提交竞态。
const observations = new Map<string, { assisted: boolean; pending: Promise<void> }>();

export function observeQuestion(
  sessionId: string,
  questionId: string,
  assisted = false,
): Promise<void> {
  const previous = observations.get(questionId);
  const entry = { assisted: assisted || previous?.assisted || false, pending: Promise.resolve() };
  entry.pending = (previous?.pending ?? Promise.resolve())
    .catch(() => {})
    .then(async () => {
      const data = await api
        .post(`sessions/${sessionId}/question-observation`, {
          json: { question_id: questionId, assisted: entry.assisted },
        })
        .json<{ assisted: boolean }>();
      entry.assisted ||= data.assisted;
    });
  observations.set(questionId, entry);
  return entry.pending;
}

export async function flushQuestionObservation(
  sessionId: string,
  questionId: string,
): Promise<void> {
  await observeQuestion(sessionId, questionId);
  observations.delete(questionId);
}
