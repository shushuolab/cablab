import { createUuid } from "@/utils/uuid";
import type { QuestionAnswer } from "@/types/session";
import api, { AppError } from "./api";
import { flushQuestionObservation } from "./session";
import type { GradingResult, Dispute } from "@/types/grading";

export async function submitAnswer(
  sessionId: string,
  questionId: string,
  userAnswer: QuestionAnswer | null,
  isGiveUp = false,
  answerDurationSeconds?: number,
): Promise<GradingResult> {
  await flushQuestionObservation(sessionId, questionId);
  return api
    .post(`sessions/${sessionId}/answer`, {
      json: {
        question_id: questionId,
        user_answer: userAnswer,
        is_give_up: isGiveUp,
        answer_duration_seconds: answerDurationSeconds,
      },
    })
    .json<GradingResult>();
}

export async function getDisputeByResponse(responseId: string): Promise<Dispute | null> {
  try {
    return await api.get(`disputes/by-response/${responseId}`).json<Dispute>();
  } catch (e: unknown) {
    if (e instanceof AppError && e.status === 404) return null;
    throw e;
  }
}

export async function createDispute(responseId: string): Promise<Dispute> {
  return api.post(`disputes/from-response/${responseId}`).json<Dispute>();
}

export async function chatDispute(disputeId: string, message: string): Promise<Dispute> {
  return api
    .post(`disputes/${disputeId}/chat`, { json: { message, request_id: createUuid() } })
    .json<Dispute>();
}

/** 追问回合进行中轮询: 当前正在执行的 web 工具 (web_search / web_fetch / null) */
export async function getDisputeAgentActivity(disputeId: string): Promise<string | null> {
  const data = await api
    .get(`disputes/${disputeId}/agent-activity`)
    .json<{ activity: string | null }>();
  return data.activity;
}

export async function generateGreeting(disputeId: string): Promise<Dispute> {
  return api.post(`disputes/${disputeId}/greeting`).json<Dispute>();
}
