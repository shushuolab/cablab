/**
 * AI 引导式创建学习目标 — API 服务。
 *
 * 所有端点(除 commit)统一返回 GuidedBundleResponse(草稿快照 + 全部消息);
 * commit 复用自由输入 finalize 的响应形状 {outline, plan}。
 */

import api, { apiFetch, AppError } from "@/services/api";
import type { LearningMode, Outline } from "@/types/outline";
import type { Plan } from "@/types/plan";
import type { GuidedBundle, GuidedFileDetail } from "@/types/guidedOutline";

export interface GuidedCommitResponse {
  outline: Outline;
  plan: Plan;
}

/** chat 与卡片动作端点阻塞到 AI 回应回合结束; 大规模联网研究回合 (为多个知识点
 * 检索并沉淀参考链接) 可能长达数分钟, 与 nginx proxy_read_timeout 300s 对齐。 */
const AGENT_TURN_TIMEOUT = 300_000;

export async function startGuidedDraft(): Promise<GuidedBundle> {
  return api.post("outlines/guided/start").json<GuidedBundle>();
}

export async function getGuidedBundle(draftId: string): Promise<GuidedBundle> {
  return api.get(`outlines/guided/${draftId}`).json<GuidedBundle>();
}

export async function sendGuidedChat(
  draftId: string,
  message: string,
  requestId?: string,
): Promise<GuidedBundle> {
  return api
    .post(`outlines/guided/${draftId}/chat`, {
      json: { message, request_id: requestId },
      timeout: AGENT_TURN_TIMEOUT,
      retry: 0,
    })
    .json<GuidedBundle>();
}

export const retryGuidedChat = (draftId: string, messageId: string) =>
  api
    .post(`outlines/guided/${draftId}/retry-chat`, {
      json: { message_id: messageId },
      timeout: AGENT_TURN_TIMEOUT,
      retry: 0,
    })
    .json<GuidedBundle>();

export const pickGuidedQuestionCount = (draftId: string, count: number) =>
  api
    .post(`outlines/guided/${draftId}/initial-question-count`, { json: { count }, retry: 0 })
    .json<GuidedBundle>();

/** 回合进行中轮询: 当前正在执行的 web 工具 (web_search / web_fetch / null) */
export async function getGuidedAgentActivity(draftId: string): Promise<string | null> {
  const data = await api
    .get(`outlines/guided/${draftId}/agent-activity`)
    .json<{ activity: string | null }>();
  return data.activity;
}

export async function pickGuidedDepth(draftId: string, depthType: string): Promise<GuidedBundle> {
  return api
    .post(`outlines/guided/${draftId}/depth`, {
      json: { depth_type: depthType },
      timeout: AGENT_TURN_TIMEOUT,
    })
    .json<GuidedBundle>();
}

export async function pickGuidedMinutes(
  draftId: string,
  dailyMinutes: number,
  silent = false,
): Promise<GuidedBundle> {
  return api
    .post(`outlines/guided/${draftId}/minutes`, {
      json: { daily_minutes: dailyMinutes },
      searchParams: { silent },
      timeout: AGENT_TURN_TIMEOUT,
    })
    .json<GuidedBundle>();
}

export async function setGuidedKpNote(
  draftId: string,
  kpId: string,
  note: string,
): Promise<GuidedBundle> {
  return api
    .post(`outlines/guided/${draftId}/kp-note`, {
      json: { kp_id: kpId, user_note: note },
      timeout: AGENT_TURN_TIMEOUT,
    })
    .json<GuidedBundle>();
}

export async function saveGuidedPreferences(
  draftId: string,
  prefs: { style_tags: string[]; style_note: string | null; general_notes: string[] },
): Promise<GuidedBundle> {
  return api
    .post(`outlines/guided/${draftId}/preferences`, {
      json: prefs,
      searchParams: { silent: true },
      timeout: AGENT_TURN_TIMEOUT,
    })
    .json<GuidedBundle>();
}

export async function saveGuidedLearningMode(
  draftId: string,
  learningMode: LearningMode,
): Promise<GuidedBundle> {
  return api
    .post(`outlines/guided/${draftId}/learning-mode`, {
      json: { learning_mode: learningMode },
      retry: 0,
    })
    .json<GuidedBundle>();
}

export async function retryGuidedGeneration(
  draftId: string,
  chapterIndex?: number,
): Promise<GuidedBundle> {
  return api
    .post(`outlines/guided/${draftId}/retry-generation`, {
      json: { chapter_index: chapterIndex ?? null },
    })
    .json<GuidedBundle>();
}

export async function restartGuidedDraft(draftId: string): Promise<GuidedBundle> {
  return api.post(`outlines/guided/${draftId}/restart`).json<GuidedBundle>();
}

/** 上传单个文件素材(multipart; 大文件+弱网, 超时放宽到 120s)。
 *
 * 必须走 apiFetch 而非 ky: ky 实例带全局 Content-Type: application/json,
 * 会覆盖 FormData 的 multipart boundary, 后端解析不到 file 字段(422)。
 * apiFetch 只注入版本头/鉴权头, 原生 fetch 遇 FormData 自动补 multipart 边界。
 */
export async function uploadGuidedFile(draftId: string, file: File): Promise<GuidedBundle> {
  const form = new FormData();
  form.append("file", file, file.name);
  const resp = await apiFetch(`/outlines/guided/${draftId}/files`, {
    method: "POST",
    body: form,
    signal: AbortSignal.timeout(120_000),
  });
  const parsed: unknown = await resp.json().catch(() => null);
  const body = (parsed ?? null) as { detail?: unknown } | null;
  if (!resp.ok) {
    const detail =
      typeof body?.detail === "string" && body.detail
        ? body.detail
        : `上传失败(HTTP ${resp.status})`;
    throw new AppError(resp.status, detail, (body as Record<string, unknown>) ?? undefined);
  }
  return parsed as GuidedBundle;
}

/** 一批文件上传完成: 追加用户消息(锚定文件清单卡) + 自动一轮 AI 回应 */
export async function notifyGuidedFiles(draftId: string, fileIds: string[]): Promise<GuidedBundle> {
  return api
    .post(`outlines/guided/${draftId}/files-notify`, {
      json: { file_ids: fileIds },
      timeout: AGENT_TURN_TIMEOUT,
    })
    .json<GuidedBundle>();
}

/** 文件素材详情(底部弹层): 消化摘要原文 + 元信息 + 分节索引 */
export async function getGuidedFileDetail(
  draftId: string,
  fileId: string,
): Promise<GuidedFileDetail> {
  return api.get(`outlines/guided/${draftId}/files/${fileId}`).json<GuidedFileDetail>();
}

/** 素材补充说明(空串清除); 服务端追加可见消息并触发 AI 回应 */
export async function setGuidedFileNote(
  draftId: string,
  fileId: string,
  note: string,
): Promise<GuidedBundle> {
  return api
    .post(`outlines/guided/${draftId}/files/${fileId}/note`, {
      json: { note },
      timeout: AGENT_TURN_TIMEOUT,
    })
    .json<GuidedBundle>();
}

/** 重试理解失败的文件 */
export async function retryGuidedFile(draftId: string, fileId: string): Promise<GuidedBundle> {
  return api.post(`outlines/guided/${draftId}/files/${fileId}/retry`).json<GuidedBundle>();
}

/** 删除文件素材(服务端追加可见用户消息) */
export async function deleteGuidedFile(draftId: string, fileId: string): Promise<GuidedBundle> {
  return api.delete(`outlines/guided/${draftId}/files/${fileId}`).json<GuidedBundle>();
}

export async function commitGuidedDraft(draftId: string): Promise<GuidedCommitResponse> {
  return api
    .post(`outlines/guided/${draftId}/commit`, { timeout: 120000 })
    .json<GuidedCommitResponse>();
}

export async function generateGuidedPoints(
  draftId: string,
  revision: number,
): Promise<GuidedBundle> {
  return api
    .post(`outlines/guided/${draftId}/generate-points`, { json: { revision } })
    .json<GuidedBundle>();
}
