import { createUuid } from "@/utils/uuid";
/**
 * 知识卡片 API — 全部端点以 kp_id 寻址 (卡片与对话都是 KP 维度,
 * 同一 KP 跨题目共享同一张卡与同一条对话)。
 */

import api from "./api";
import type {
  CardChatClearResult,
  CardChatTurnResult,
  KnowledgeCardBundle,
} from "@/types/knowledgeCard";

export async function getKnowledgeCard(kpId: string): Promise<KnowledgeCardBundle> {
  return api.get(`knowledge-cards/${kpId}`).json<KnowledgeCardBundle>();
}

/** 首次触发与重试合一 (服务端 ready 时 409) */
export async function generateKnowledgeCard(kpId: string): Promise<KnowledgeCardBundle> {
  return api.post(`knowledge-cards/${kpId}/generate`).json<KnowledgeCardBundle>();
}

export async function sendCardChat(kpId: string, message: string): Promise<CardChatTurnResult> {
  return api
    .post(`knowledge-cards/${kpId}/chat`, { json: { message, request_id: createUuid() } })
    .json<CardChatTurnResult>();
}

/** 清空 = 服务端墓碑水位 (消息不物理删, 摘要消化后才删), 前端按返回水位过滤 */
export async function clearCardChat(kpId: string): Promise<CardChatClearResult> {
  return api.post(`knowledge-cards/${kpId}/chat/clear`).json<CardChatClearResult>();
}

/** 回合进行中的 web 工具活动 (三点气泡旁文案, 配方同问一问) */
export async function getCardChatActivity(kpId: string): Promise<string | null> {
  const res = await api
    .get(`knowledge-cards/${kpId}/agent-activity`)
    .json<{ activity: string | null }>();
  return res.activity;
}
