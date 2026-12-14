import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import ChatInput from "@/components/common/ChatInput";
import { ChatAttachmentProvider } from "@/components/common/ChatAttachments";
import PressButton from "@/components/ui/PressButton";
import UIIcon from "@/components/ui/UIIcon";
import GuidedConversationLayout from "./GuidedConversationLayout";
import GuidedMessageList from "./GuidedMessageList";
import LearningSettingsSheet from "./LearningSettingsSheet";
import SuggestionChips from "./SuggestionChips";
import { getDailyQueue, getPlanForOutline } from "@/services/plan";
import { AppError } from "@/services/api";
import {
  getOutlineEdit,
  sendOutlineEdit,
  saveOutlineEdit,
  getOutlineEditActivity,
  retryOutlineEdit,
  saveOutlineSettings,
} from "@/services/outlineEdit";
import type { OutlineEditBundle } from "@/services/outlineEdit";
import { useToastStore } from "@/stores/toast";
import { goalMemoryKey } from "@/utils/goalConversationMemory";
import { createUuid } from "@/utils/uuid";
import type { GuidedMessage, LearningPreferences } from "@/types/guidedOutline";

const noAction = async () => {};
type Action = "chat" | "commit" | "settings";

export default function ExistingOutlineConversation({ outlineId }: { outlineId: string }) {
  const navigate = useNavigate();
  const [bundle, setBundle] = useState<OutlineEditBundle | null>(null);
  const [optimistic, setOptimistic] = useState<GuidedMessage[]>([]);
  const [pending, setPending] = useState<Action | null>(null);
  const [error, setError] = useState("");
  const [studyTarget, setStudyTarget] = useState("");
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [attachmentBusy, setAttachmentBusy] = useState(false);
  const lastRequest = useRef<{ text: string; id: string } | null>(null);
  const inFlight = useRef(false);
  const active = useRef(true);
  const latestBundle = useRef<OutlineEditBundle | null>(null);
  const settingsQueue = useRef<Promise<unknown>>(Promise.resolve());
  const showToast = useToastStore((s) => s.showToast);
  const apply = useCallback((next: OutlineEditBundle) => {
    latestBundle.current = next;
    if (!active.current) return;
    setBundle(next);
    setOptimistic([]);
  }, []);
  const refresh = useCallback(async () => {
    try {
      apply(await getOutlineEdit(outlineId));
    } catch (e) {
      if (active.current) setError(e instanceof Error ? e.message : "对话加载失败，请重试");
    }
  }, [outlineId, apply]);
  useEffect(() => {
    active.current = true;
    void refresh();
    return () => {
      active.current = false;
    };
  }, [refresh]);
  const serverPending = bundle?.chat_pending ?? false;
  useEffect(() => {
    if (!serverPending || pending !== null) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const fresh = await getOutlineEdit(outlineId);
        if (cancelled) return;
        apply(fresh);
        if (!fresh.chat_pending) return;
      } catch {
        /* Retry reads without sending a duplicate message. */
      }
      if (!cancelled) timer = setTimeout(() => void poll(), 2000);
    }
    timer = setTimeout(() => void poll(), 1000);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [outlineId, pending, serverPending, apply]);
  async function act(kind: Action, work: () => Promise<OutlineEditBundle>): Promise<boolean> {
    if (inFlight.current) return false;
    inFlight.current = true;
    setPending(kind);
    if (kind !== "settings") {
      setError("");
      setStudyTarget("");
    }
    try {
      const next = await work();
      latestBundle.current = next;
      if (active.current) {
        apply(next);
        if (kind === "chat") lastRequest.current = null;
        if (kind === "commit") showToast("修改已保存");
      }
      return true;
    } catch (e) {
      if (!active.current) return false;
      const detail = e instanceof AppError ? e.data?.detail : null;
      if (detail && typeof detail === "object" && "session_id" in detail)
        setStudyTarget(`session_id=${String(detail.session_id)}`);
      if (kind !== "settings") setError(e instanceof Error ? e.message : "操作失败，请重试");
      try {
        const fresh = await getOutlineEdit(outlineId);
        apply(fresh);
        if (kind === "chat" && (fresh.chat_pending || fresh.turn?.status === "succeeded"))
          setError("");
      } catch {
        /* Keep the current conversation while offline. */
      }
      return false;
    } finally {
      inFlight.current = false;
      if (active.current) setPending(null);
    }
  }
  const send = (text: string) => {
    if (!bundle || inFlight.current || serverPending) return;
    const id = createUuid();
    lastRequest.current = { text, id };
    setOptimistic([
      {
        id: `local-${id}`,
        seq: Number.MAX_SAFE_INTEGER,
        role: "user",
        content: text,
        meta: null,
        created_at: new Date().toISOString(),
      },
    ]);
    void act("chat", () => sendOutlineEdit(outlineId, bundle.revision, text, id));
  };
  const retry = async () => {
    if (!bundle) {
      setError("");
      await refresh();
      return;
    }
    if (bundle.turn?.status === "failed")
      await act("chat", () => retryOutlineEdit(outlineId, bundle.turn!.message_id));
    else if (lastRequest.current) {
      const request = lastRequest.current;
      await act("chat", () =>
        sendOutlineEdit(outlineId, bundle.revision, request.text, request.id),
      );
    } else {
      setError("");
      await refresh();
    }
  };
  const save = async () => {
    if (!bundle) return;
    let target = "";
    const ok = await act("commit", async () => {
      const plan = await getPlanForOutline(outlineId);
      if (plan?.status === "active" && (await getDailyQueue(plan.id)).total > 0) {
        target = `plan_id=${plan.id}&auto_start=1`;
        throw new Error("请先完成今日学习，再应用知识点修改。调整方案已保留。");
      }
      return saveOutlineEdit(outlineId, bundle.revision, bundle.base_revision);
    });
    if (!ok && target) setStudyTarget(target);
    if (!ok)
      throw new Error(
        target
          ? "请先完成今日学习，再应用修改。调整方案已保留。"
          : "修改尚未应用，方案已保留。请返回对话查看原因。",
      );
  };
  const settings = async (values: {
    daily_minutes?: number;
    preferences?: LearningPreferences;
  }) => {
    const result = settingsQueue.current.then(() => {
      const current = latestBundle.current;
      if (!current) return false;
      return act("settings", () => saveOutlineSettings(outlineId, current.revision, values));
    });
    settingsQueue.current = result.catch(() => false);
    return result;
  };
  const busy = pending !== null || serverPending || attachmentBusy;
  const draft = bundle?.conversation.draft;
  const failed = bundle?.turn?.status === "failed";
  return (
    <ChatAttachmentProvider
      scope="edit"
      ownerId={outlineId}
      disabled={busy}
      onBusyChange={setAttachmentBusy}
      onRefresh={refresh}
      onConversation={(reply) => apply(reply as OutlineEditBundle)}
    >
      <GuidedConversationLayout
        title="调整目标"
        headerAction={
          <PressButton
            className="go-icon-btn"
            aria-label="学习设置"
            disabled={!draft || busy}
            onClick={() => setSettingsOpen(true)}
          >
            <UIIcon name="settings" />
          </PressButton>
        }
        onBack={() => navigate("/", { replace: true })}
        busy={busy}
        loading={!bundle && !error}
        error={
          (error || failed) && (
            <>
              {error || "这次处理未完成，你的消息已保留。"}{" "}
              <PressButton
                className="go-retry-btn"
                disabled={busy}
                onClick={() => (studyTarget ? navigate(`/learn?${studyTarget}`) : void retry())}
              >
                {studyTarget
                  ? "去完成学习"
                  : failed || (error && optimistic.length > 0)
                    ? "重试这条消息"
                    : "重新加载"}
              </PressButton>
            </>
          )
        }
        footer={
          draft && (
            <>
              <SuggestionChips draft={draft} mode="edit" disabled={busy} onSend={send} />
              <ChatInput
                key={outlineId}
                storageKey={goalMemoryKey(outlineId, "input")}
                disabled={busy}
                onSend={send}
              />
            </>
          )
        }
        overlays={
          settingsOpen &&
          draft && (
            <LearningSettingsSheet
              ownerId={outlineId}
              minutes={draft.daily_minutes}
              preferences={draft.preferences}
              busy={serverPending || attachmentBusy || pending === "chat" || pending === "commit"}
              onMinutes={(daily_minutes) => settings({ daily_minutes })}
              onPreferences={(preferences) => settings({ preferences })}
              onClose={() => setSettingsOpen(false)}
            />
          )
        }
      >
        {draft && (
          <GuidedMessageList
            draft={draft}
            messages={[...bundle.conversation.messages, ...optimistic]}
            mode="edit"
            editSummary={bundle}
            chatSending={pending === "chat" || serverPending}
            aiTurnPending={attachmentBusy}
            busy={busy}
            committing={pending === "commit"}
            getActivity={() => getOutlineEditActivity(outlineId)}
            onPickDepth={noAction}
            onPickMinutes={noAction}
            onKpNote={noAction}
            onRetry={noAction}
            onCommit={save}
            onSavePreferences={noAction}
          />
        )}
      </GuidedConversationLayout>
    </ChatAttachmentProvider>
  );
}
