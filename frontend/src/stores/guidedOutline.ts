import { completeGuide } from "@/stores/onboarding";
/**
 * AI 引导式创建学习目标 — 页面状态 store。
 *
 * 数据流: 所有写操作(聊天/卡片动作/重试/重开)都返回完整 bundle,
 * applyBundle 是唯一的状态写入路径。生成期间 2s 轮询 bundle,
 * 条件消失自动停。flowId 陈旧守卫: reset() 轮换 flowId,
 * 在途响应过期即丢弃。
 */

import { create } from "zustand";

import { AppError } from "@/services/api";
import * as guidedApi from "@/services/guidedOutline";
import type { GuidedCommitResponse } from "@/services/guidedOutline";
import type { LearningMode } from "@/types/outline";
import type { GoalTurn, GuidedBundle, GuidedDraft, GuidedMessage } from "@/types/guidedOutline";
import { useToastStore } from "@/stores/toast";

const POLL_INTERVAL_MS = 2000;
/** 聊天超时后的单次重同步延迟(服务端回合通常已完成) */
const RESYNC_DELAY_MS = 6000;

function newFlowId(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
        const r = Math.floor(Math.random() * 16);
        return (c === "x" ? r : (r & 3) | 8).toString(16);
      });
}

function errMsg(e: unknown): string {
  return e instanceof AppError ? e.detail : String(e);
}

/** 本地乐观消息的临时 id(服务端 bundle 返回后整体替换) */
let localSeq = 0;
function localMessage(content: string): GuidedMessage {
  localSeq += 1;
  return {
    id: `local-${Date.now()}-${localSeq}`,
    seq: Number.MAX_SAFE_INTEGER - localSeq,
    role: "user",
    content,
    meta: null,
    created_at: new Date().toISOString(),
  };
}

/** 是否需要轮询(后台生成、深度选项准备中或文件素材理解中) */
function needsPolling(draft: GuidedDraft | null): boolean {
  if (!draft || draft.status !== "active") return false;
  return (
    draft.generation_status === "generating" ||
    draft.generation_status === "revising" ||
    draft.depth_options_status === "generating" ||
    (draft.files ?? []).some((f) => f.status === "parsing" || f.status === "digesting")
  );
}

export type GuidedActionKind =
  | "depth"
  | "minutes"
  | "kp-note"
  | "prefs"
  | "learning-mode"
  | "retry"
  | "restart"
  | "commit"
  | "files"
  | "file-note";

interface GuidedOutlineState {
  flowId: string;
  draftId: string | null;
  draft: GuidedDraft | null;
  messages: GuidedMessage[];
  turn: GoalTurn | null;
  failedRequest: { id: string; text: string } | null;
  booting: boolean;
  chatSending: boolean;
  actionPending: GuidedActionKind | null;
  /** 本地上传中的文件数(选择文件到 files-notify 之间) */
  error: string | null;
  softNotice: string | null;
  commitResult: GuidedCommitResponse | null;
  pollTimer: ReturnType<typeof setInterval> | null;
  resyncTimer: ReturnType<typeof setTimeout> | null;

  startOrResume: () => Promise<{ ok: boolean }>;
  sendChat: (text: string) => Promise<void>;
  pickDepth: (depthType: string) => Promise<void>;
  pickMinutes: (minutes: number, silent?: boolean) => Promise<boolean>;
  pickQuestionCount: (count: number) => Promise<void>;
  retryChat: () => Promise<void>;
  saveKpNote: (kpId: string, note: string) => Promise<void>;
  savePreferences: (prefs: {
    style_tags: string[];
    style_note: string | null;
    general_notes: string[];
  }) => Promise<boolean>;
  saveLearningMode: (mode: LearningMode) => Promise<boolean>;
  retryGeneration: (chapterIndex?: number) => Promise<void>;
  restart: () => Promise<{ ok: boolean }>;
  commit: () => Promise<{ ok: boolean }>;
  applyAttachmentReply: (bundle: GuidedBundle) => void;
  clearSoftNotice: () => void;
  reset: () => void;
}

export const useGuidedOutlineStore = create<GuidedOutlineState>((set, get) => {
  /** 根据当前草稿状态启停 2s 轮询 */
  function syncPolling(flowId: string) {
    const { draft, pollTimer } = get();
    const needed = needsPolling(draft) || get().turn?.status === "running";
    if (needed && pollTimer === null) {
      let polling = false;
      const timer = setInterval(async () => {
        if (polling) return;
        polling = true;
        const state = get();
        if (state.flowId !== flowId || !state.draftId) {
          clearInterval(timer);
          return;
        }
        try {
          const bundle = await guidedApi.getGuidedBundle(state.draftId);
          if (get().flowId !== flowId) return;
          set({ draft: bundle.draft, messages: bundle.messages, turn: bundle.turn ?? null });
          if (!needsPolling(bundle.draft) && bundle.turn?.status !== "running") {
            clearInterval(timer);
            if (get().pollTimer === timer) set({ pollTimer: null });
          }
        } catch {
          // 下一次查询继续同步。
        } finally {
          polling = false;
        }
      }, POLL_INTERVAL_MS);
      set({ pollTimer: timer });
    } else if (!needed && pollTimer !== null) {
      clearInterval(pollTimer);
      set({ pollTimer: null });
    }
  }

  function applyBundle(bundle: GuidedBundle, flowId: string) {
    if (get().flowId !== flowId) return;
    set({
      draftId: bundle.draft.id,
      draft: bundle.draft,
      messages: bundle.messages,
      turn: bundle.turn ?? null,
    });
    syncPolling(flowId);
  }

  function scheduleResync(flowId: string, delayMs: number = RESYNC_DELAY_MS) {
    const prev = get().resyncTimer;
    if (prev) clearTimeout(prev);
    const timer = setTimeout(async () => {
      const state = get();
      if (state.flowId !== flowId || !state.draftId) return;
      try {
        const bundle = await guidedApi.getGuidedBundle(state.draftId);
        if (get().flowId !== flowId) return;
        set({
          draft: bundle.draft,
          messages: bundle.messages,
          turn: bundle.turn ?? null,
          softNotice: null,
        });
        syncPolling(flowId);
      } catch {
        // 静默: 用户可继续操作
      }
    }, delayMs);
    set({ resyncTimer: timer });
  }

  /** 卡片/动作类请求的公共包装: pending 标记 + flowId 守卫 + 409 busy toast */
  async function runCardAction(
    kind: GuidedActionKind,
    fn: () => Promise<GuidedBundle>,
    inlineError = false,
  ): Promise<boolean> {
    const flowId = get().flowId;
    if (!get().draftId || get().actionPending) return false;
    set({ actionPending: kind, ...(inlineError ? {} : { error: null }) });
    try {
      const bundle = await fn();
      if (get().flowId !== flowId) return false;
      applyBundle(bundle, flowId);
      if (kind === "prefs") completeGuide("preferences");
      if (kind === "kp-note") completeGuide("kp-requirements");
      set({ actionPending: null });
      return true;
    } catch (e) {
      if (get().flowId !== flowId) return false;
      set({ actionPending: null });
      if (e instanceof AppError && e.status === 409) {
        if (!inlineError) useToastStore.getState().showToast(e.detail);
        scheduleResync(flowId);
        return false;
      }
      if (!inlineError) set({ error: errMsg(e) });
      scheduleResync(flowId, 0);
      return false;
    }
  }

  let settingsQueue: Promise<unknown> = Promise.resolve();
  function saveSetting(
    kind: "minutes" | "prefs" | "learning-mode",
    request: (draftId: string) => Promise<GuidedBundle>,
    inlineError = true,
  ): Promise<boolean> {
    const { draftId, flowId } = get();
    if (!draftId) return Promise.resolve(false);
    const result = settingsQueue.then(async () => {
      if (get().flowId === flowId) return runCardAction(kind, () => request(draftId), inlineError);
      try {
        await request(draftId);
        return true;
      } catch {
        return false;
      }
    });
    settingsQueue = result.catch(() => false);
    return result;
  }

  return {
    flowId: newFlowId(),
    draftId: null,
    draft: null,
    messages: [],
    turn: null,
    failedRequest: null,
    booting: true,
    chatSending: false,
    actionPending: null,
    error: null,
    softNotice: null,
    commitResult: null,
    pollTimer: null,
    resyncTimer: null,

    startOrResume: async () => {
      const flowId = get().flowId;
      set({ booting: true, error: null });
      try {
        const bundle = await guidedApi.startGuidedDraft();
        if (get().flowId !== flowId) return { ok: false };
        set({
          draftId: bundle.draft.id,
          draft: bundle.draft,
          messages: bundle.messages,
          turn: bundle.turn ?? null,
          booting: false,
        });
        syncPolling(flowId);
        return { ok: true };
      } catch (e) {
        if (get().flowId !== flowId) return { ok: false };
        set({ error: errMsg(e), booting: false });
        return { ok: false };
      }
    },

    sendChat: async (text: string) => {
      const { draftId, flowId } = get();
      if (!draftId || get().chatSending || get().turn?.status === "running") return;
      const requestId = newFlowId();
      set({
        failedRequest: { id: requestId, text },
        error: null,
        chatSending: true,
        softNotice: null,
        messages: [...get().messages, localMessage(text)],
      });
      try {
        const bundle = await guidedApi.sendGuidedChat(draftId, text, requestId);
        if (get().flowId !== flowId) return;
        applyBundle(bundle, flowId);
        set({ chatSending: false, failedRequest: null });
      } catch (e) {
        if (get().flowId !== flowId) return;
        set({ chatSending: false });
        if (e instanceof AppError && e.status === 409) {
          useToastStore.getState().showToast(e.detail);
          scheduleResync(flowId);
          return;
        }
        if (e instanceof AppError && e.status === 0) {
          // 超时/断网: 服务端回合可能已完成, 延迟单次重同步
          set({ softNotice: "响应超时，正在同步…" });
          scheduleResync(flowId);
          return;
        }
        // 502 等: 提示 + 立即重同步(拉回服务端已落库的消息)
        set({ error: errMsg(e) });
        scheduleResync(flowId, 0);
      }
    },

    pickDepth: async (depthType: string) => {
      await runCardAction("depth", () => guidedApi.pickGuidedDepth(get().draftId!, depthType));
    },

    pickMinutes: async (minutes: number, silent = false) => {
      return saveSetting(
        "minutes",
        (id) => guidedApi.pickGuidedMinutes(id, minutes, silent),
        silent,
      );
    },

    saveKpNote: async (kpId: string, note: string) => {
      if (
        !(await runCardAction("kp-note", () =>
          guidedApi.setGuidedKpNote(get().draftId!, kpId, note),
        ))
      )
        throw new Error("学习要求未保存，请重试。输入已保留。");
    },

    savePreferences: async (prefs) => {
      return saveSetting("prefs", (id) => guidedApi.saveGuidedPreferences(id, prefs));
    },

    saveLearningMode: async (mode) => {
      return saveSetting("learning-mode", (id) => guidedApi.saveGuidedLearningMode(id, mode));
    },

    pickQuestionCount: async (count) => {
      await runCardAction("minutes", () =>
        guidedApi.pickGuidedQuestionCount(get().draftId!, count),
      );
    },

    retryChat: async () => {
      const { draftId, flowId, turn, failedRequest } = get();
      if (!draftId || get().chatSending || turn?.status === "running") return;
      set({ chatSending: true, error: null, softNotice: null });
      try {
        const bundle =
          turn?.status === "failed"
            ? await guidedApi.retryGuidedChat(draftId, turn.message_id)
            : failedRequest
              ? await guidedApi.sendGuidedChat(draftId, failedRequest.text, failedRequest.id)
              : await guidedApi.getGuidedBundle(draftId);
        applyBundle(bundle, flowId);
        if (get().flowId === flowId) set({ failedRequest: null });
      } catch (e) {
        if (get().flowId === flowId) {
          set({ error: errMsg(e) });
          scheduleResync(flowId, 0);
        }
      } finally {
        if (get().flowId === flowId) set({ chatSending: false });
      }
    },

    retryGeneration: async (chapterIndex?: number) => {
      await runCardAction("retry", () =>
        get().draft?.generation_status === "awaiting_confirmation"
          ? guidedApi.generateGuidedPoints(get().draftId!, get().draft!.revision)
          : guidedApi.retryGuidedGeneration(get().draftId!, chapterIndex),
      );
    },

    restart: async () => {
      const { draftId, flowId } = get();
      if (!draftId) return { ok: false };
      set({ actionPending: "restart", error: null });
      try {
        const bundle = await guidedApi.restartGuidedDraft(draftId);
        if (get().flowId !== flowId) return { ok: false };
        applyBundle(bundle, flowId);
        set({ actionPending: null });
        return { ok: true };
      } catch (e) {
        if (get().flowId !== flowId) return { ok: false };
        set({ error: errMsg(e), actionPending: null });
        return { ok: false };
      }
    },

    commit: async () => {
      const { draftId, flowId } = get();
      if (!draftId) return { ok: false };
      set({ actionPending: "commit", error: null });
      try {
        const result = await guidedApi.commitGuidedDraft(draftId);
        if (get().flowId !== flowId) return { ok: false };
        // commitResult 即 /outlines/new/done 成功页的数据源 {outline, plan}
        set({ commitResult: result, actionPending: null });
        return { ok: true };
      } catch (e) {
        if (get().flowId !== flowId) return { ok: false };
        set({ error: errMsg(e), actionPending: null });
        useToastStore.getState().showToast(errMsg(e));
        return { ok: false };
      }
    },

    clearSoftNotice: () => set({ softNotice: null }),

    applyAttachmentReply: (bundle) => applyBundle(bundle, get().flowId),

    reset: () => {
      const { pollTimer, resyncTimer } = get();
      if (pollTimer) clearInterval(pollTimer);
      if (resyncTimer) clearTimeout(resyncTimer);
      set({
        flowId: newFlowId(),
        draftId: null,
        draft: null,
        messages: [],
        turn: null,
        failedRequest: null,
        booting: true,
        chatSending: false,
        actionPending: null,
        error: null,
        softNotice: null,
        commitResult: null,
        pollTimer: null,
        resyncTimer: null,
      });
    },
  };
});
