/**
 * 知识卡片 store — 按 kp_id 缓存卡片与对话 (内存级, 不落 localStorage)。
 *
 * 核心语义:
 * - 同 KP 跨题目一致: 题目到达时 prefetch 仅读取已有卡片，不触发生成;
 * - 主动打开: openCard 等待读取完成，仅在用户主动打开缺失卡片后 POST generate;
 * - 已接受的任务每 2s 轮询至 ready/failed
 *   (准备超过180s后降低轮询频率，继续等待结果);
 * - 对话回合乐观更新: 用户消息立即上屏, 服务端返回后以权威可见消息列表整体替换,
 *   失败回滚 + toast;
 * - resetTimers 只清轮询, byKp 缓存跨会话保留 (同 KP 重入省一次拉取)。
 */

import { create } from "zustand";
import * as cardApi from "@/services/knowledgeCard";
import type { CardChatMessage, KnowledgeCardBundle } from "@/types/knowledgeCard";
import { useToastStore } from "@/stores/toast";

const POLL_INTERVAL_MS = 2000;
// 长时间准备时降低轮询频率，继续等待后台完成，不向用户暴露后台重试机制。
const SLOW_POLL_AFTER_MS = 180_000;
const SLOW_POLL_INTERVAL_MS = 6000;

export interface CardEntry {
  bundle: KnowledgeCardBundle | null;
  /** 首次拉取/生成派发进行中 (尚无 bundle 时驱动骨架屏) */
  loading: boolean;
  /** 对话回合进行中 (思考气泡) */
  chatLoading: boolean;
  /** 拉取/生成派发失败 (网络层) */
  error: string | null;
  /** 轮询超时 — 本地视为生成失败, 可重试 */
  pollTimedOut: boolean;
}

interface KnowledgeCardState {
  byKp: Record<string, CardEntry>;
  prefetch: (kpId: string) => Promise<void>;
  openCard: (kpId: string) => Promise<void>;
  retryGenerate: (kpId: string) => Promise<void>;
  sendChat: (kpId: string, message: string) => Promise<void>;
  clearChat: (kpId: string) => Promise<void>;
  resetTimers: () => void;
}

/** 模块级轮询定时器 (照 session store 的模块级私有 timer 惯例, 不进 zustand state) */
const pollTimers = new Map<string, number>();
const pollStarts = new Map<string, number>();
const inFlight = new Map<string, Promise<void>>();

async function singleFlight(kpId: string, work: () => Promise<void>): Promise<void> {
  const pending = inFlight.get(kpId);
  if (pending) return pending;
  const task = work();
  inFlight.set(kpId, task);
  try {
    await task;
  } finally {
    if (inFlight.get(kpId) === task) inFlight.delete(kpId);
  }
}

function stopPoll(kpId: string) {
  const timer = pollTimers.get(kpId);
  if (timer !== undefined) window.clearInterval(timer);
  pollTimers.delete(kpId);
  pollStarts.delete(kpId);
}

function errMsg(e: unknown): string {
  return e instanceof Error && e.message ? e.message : "操作失败, 请稍后重试";
}

function emptyEntry(): CardEntry {
  return {
    bundle: null,
    loading: false,
    chatLoading: false,
    error: null,
    pollTimedOut: false,
  };
}

export const useKnowledgeCardStore = create<KnowledgeCardState>()((set, get) => {
  const patch = (kpId: string, p: Partial<CardEntry>) =>
    set((s) => {
      const prev = s.byKp[kpId];
      if (!prev) return s;
      return { byKp: { ...s.byKp, [kpId]: { ...prev, ...p } } };
    });

  const ensureEntry = (kpId: string) =>
    set((s) => {
      const prev = s.byKp[kpId];
      if (!prev) return { byKp: { ...s.byKp, [kpId]: emptyEntry() } };
      return s;
    });

  const startPolling = (kpId: string) => {
    if (pollTimers.has(kpId)) return;
    pollStarts.set(kpId, Date.now());
    let lastPolledAt = 0;
    let polling = false;
    const timer = window.setInterval(() => {
      const now = Date.now();
      const started = pollStarts.get(kpId) ?? now;
      if (
        polling ||
        (now - started > SLOW_POLL_AFTER_MS && now - lastPolledAt < SLOW_POLL_INTERVAL_MS)
      )
        return;
      lastPolledAt = now;
      polling = true;
      void (async () => {
        try {
          const bundle = await cardApi.getKnowledgeCard(kpId);
          if (!get().byKp[kpId] || pollTimers.get(kpId) !== timer) return;
          patch(kpId, { bundle, loading: false, error: null, pollTimedOut: false });
          if (bundle.status === "ready" || bundle.status === "failed") stopPoll(kpId);
        } catch {
          // 单次轮询失败静默，继续等候后台完成。
        } finally {
          polling = false;
        }
      })();
    }, POLL_INTERVAL_MS);
    pollTimers.set(kpId, timer);
  };

  const routeByStatus = (kpId: string, bundle: KnowledgeCardBundle) => {
    patch(kpId, { bundle, loading: false, error: null });
    if (bundle.status === "pending" || bundle.status === "generating") startPolling(kpId);
    else stopPoll(kpId);
  };

  return {
    byKp: {},

    prefetch: async (kpId) => {
      ensureEntry(kpId);
      const pending = inFlight.get(kpId);
      if (pending) return pending;
      const entry = get().byKp[kpId];
      if (entry?.bundle && ["pending", "generating"].includes(entry.bundle.status)) {
        startPolling(kpId);
        return;
      }
      // 已有结果 / 在途 / 轮询中 → 幂等跳过 (题目到达与卡面挂载都会调)
      if (!entry || entry.bundle || entry.loading || pollTimers.has(kpId)) return;
      await singleFlight(kpId, async () => {
        patch(kpId, { loading: true, error: null, pollTimedOut: false });
        try {
          const bundle = await cardApi.getKnowledgeCard(kpId);
          routeByStatus(kpId, bundle);
        } catch (e) {
          patch(kpId, { loading: false, error: errMsg(e) });
        }
      });
    },

    openCard: async (kpId) => {
      await get().prefetch(kpId);
      if (get().byKp[kpId]?.bundle?.status === "not_generated") {
        await get().retryGenerate(kpId);
      }
    },

    retryGenerate: async (kpId) => {
      ensureEntry(kpId);
      await singleFlight(kpId, async () => {
        stopPoll(kpId);
        patch(kpId, { loading: true, error: null, pollTimedOut: false });
        try {
          const bundle = await cardApi.generateKnowledgeCard(kpId);
          routeByStatus(kpId, bundle);
        } catch (e) {
          patch(kpId, { loading: false, error: errMsg(e) });
        }
      });
    },

    sendChat: async (kpId, message) => {
      const entry = get().byKp[kpId];
      if (!entry || entry.chatLoading) return;
      const prevMessages = entry.bundle?.conversation?.messages ?? [];
      const prevCleared = entry.bundle?.conversation?.cleared_upto_seq ?? 0;
      // 乐观上屏 (负 seq = 临时键, 服务端返回后整体替换)
      const optimistic: CardChatMessage = {
        seq: -Date.now(),
        role: "user",
        content: message,
        created_at: new Date().toISOString(),
      };
      const withOptimistic = entry.bundle
        ? {
            ...entry.bundle,
            conversation: {
              messages: [...prevMessages, optimistic],
              cleared_upto_seq: prevCleared,
            },
          }
        : entry.bundle;
      patch(kpId, { chatLoading: true, bundle: withOptimistic });
      try {
        const res = await cardApi.sendCardChat(kpId, message);
        const cur = get().byKp[kpId];
        if (!cur) return;
        patch(kpId, {
          chatLoading: false,
          bundle: cur.bundle
            ? {
                ...cur.bundle,
                card: res.card ?? cur.bundle.card,
                revision: res.revision,
                sources: res.sources ?? [],
                conversation: {
                  messages: res.messages,
                  cleared_upto_seq: res.cleared_upto_seq,
                },
              }
            : cur.bundle,
        });
      } catch (e) {
        const cur = get().byKp[kpId];
        if (!cur) return;
        // 回滚乐观消息 (与 dispute 语义一致: AI 失败则用户消息不落库, 可重发)
        patch(kpId, {
          chatLoading: false,
          bundle: cur.bundle
            ? {
                ...cur.bundle,
                conversation: { messages: prevMessages, cleared_upto_seq: prevCleared },
              }
            : cur.bundle,
        });
        useToastStore.getState().showToast(errMsg(e));
        throw e;
      }
    },

    clearChat: async (kpId) => {
      const entry = get().byKp[kpId];
      if (!entry?.bundle) return;
      try {
        const res = await cardApi.clearCardChat(kpId);
        const cur = get().byKp[kpId];
        if (!cur) return;
        const messages = (cur.bundle?.conversation?.messages ?? []).filter(
          (m) => m.seq > res.cleared_upto_seq,
        );
        patch(kpId, {
          bundle: cur.bundle
            ? {
                ...cur.bundle,
                conversation: {
                  messages,
                  cleared_upto_seq: res.cleared_upto_seq,
                },
              }
            : cur.bundle,
        });
      } catch (e) {
        useToastStore.getState().showToast(errMsg(e));
      }
    },

    resetTimers: () => {
      for (const kpId of [...pollTimers.keys()]) stopPoll(kpId);
    },
  };
});
