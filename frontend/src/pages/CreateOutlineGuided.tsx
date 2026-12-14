import GuideHint from "@/components/onboarding/GuideHint";
/**
 * AI 引导创建 — 对话式创建学习目标页(/outlines/new/guided)。
 *
 * 全高沉浸对话布局: PageHeader + 消息时间线(气泡+结构化卡片)
 * + 快捷建议 chips + 输入栏。挂载即 startOrResume(每用户唯一草稿, 自动续聊);
 * commit 成功后种入 wizard store 并复用现有 /outlines/new/done 成功页。
 */

import { useEffect, useRef, useState } from "react";
import { useLocation, useNavigate, useParams } from "react-router-dom";
import type { FC } from "react";

import AlertDialog from "@/components/AlertDialog";
import ChatInput from "@/components/common/ChatInput";
import { ChatAttachmentProvider } from "@/components/common/ChatAttachments";
import type { GuidedBundle } from "@/types/guidedOutline";

import GuidedMessageList from "@/components/guided/GuidedMessageList";
import LearningSettingsSheet from "@/components/guided/LearningSettingsSheet";
import PressButton from "@/components/ui/PressButton";
import UIIcon from "@/components/ui/UIIcon";
import { clearGoalMemory, goalMemoryKey } from "@/utils/goalConversationMemory";
import GuidedConversationLayout from "@/components/guided/GuidedConversationLayout";
import ExistingOutlineConversation from "@/components/guided/ExistingOutlineConversation";
import SuggestionChips from "@/components/guided/SuggestionChips";

import { getGuidedBundle } from "@/services/guidedOutline";
import { useGuidedOutlineStore } from "@/stores/guidedOutline";

const NewOutlineConversation: FC = () => {
  const navigate = useNavigate();
  const location = useLocation();
  const topic = typeof location.state?.topic === "string" ? location.state.topic : "";
  const {
    draft,
    messages,
    booting,
    chatSending,
    actionPending,
    error,
    softNotice,
    startOrResume,
    sendChat,
    pickDepth,
    pickMinutes,
    pickQuestionCount,
    retryChat,
    turn,
    failedRequest,
    saveKpNote,
    savePreferences,
    saveLearningMode,
    retryGeneration,
    restart,
    commit,
    reset,
  } = useGuidedOutlineStore();

  const [settingsOpen, setSettingsOpen] = useState(false);
  const [restartOpen, setRestartOpen] = useState(false);
  const [attachmentBusy, setAttachmentBusy] = useState(false);

  const busyRef = useRef(false);
  useEffect(() => {
    if (!draft) return;
    const refresh = () => {
      if (document.visibilityState !== "visible" || busyRef.current) return;
      void getGuidedBundle(draft.id)
        .then((bundle) => {
          if (useGuidedOutlineStore.getState().draftId === draft.id)
            useGuidedOutlineStore.getState().applyAttachmentReply(bundle);
        })
        .catch(() => {});
    };
    const onVisible = () => refresh();
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [draft]);
  const startedRef = useRef(false);

  // 挂载即开始/续聊(StrictMode 双挂载守卫)
  useEffect(() => {
    if (startedRef.current) return;
    startedRef.current = true;
    void startOrResume();
  }, [startOrResume]);

  const busy =
    chatSending || turn?.status === "running" || actionPending !== null || attachmentBusy;
  useEffect(() => {
    busyRef.current = busy;
  }, [busy]);
  // 这几类动作后端会跑一轮 AI(卡片动作回应 / commit 前的备注检查点轮) —
  // 等待期间显示思考气泡(并轮询 activity 文案, 如「正在记录关键信息」)
  const aiTurnPending =
    actionPending === "depth" ||
    actionPending === "files" ||
    actionPending === "file-note" ||
    actionPending === "commit";

  // 草稿已提交(例如从成功页返回): 回首页
  useEffect(() => {
    if (draft?.stage === "done") {
      navigate("/", { replace: true });
    }
  }, [draft?.stage, navigate]);

  const handleBack = () => {
    reset();
    navigate("/", { replace: true });
  };

  const handleCommit = async () => {
    const res = await commit();
    if (res.ok) {
      if (draft) clearGoalMemory(draft.id);
      navigate("/outlines/new/done", { replace: true });
    } else {
      throw new Error(useGuidedOutlineStore.getState().error || "目标尚未创建，请重试。");
    }
  };

  const handleRestart = async () => {
    setRestartOpen(false);
    const previousId = draft?.id;
    const res = await restart();
    if (res.ok) {
      if (previousId) clearGoalMemory(previousId);
      startedRef.current = true;
    }
  };

  return (
    <ChatAttachmentProvider
      scope="guided"
      ownerId={draft?.id ?? null}
      resetKey={draft?.revision}
      autoAdoptReady={draft?.generation_status === "completed"}
      disabled={busy}
      onBusyChange={setAttachmentBusy}
      onConversation={(reply) =>
        useGuidedOutlineStore.getState().applyAttachmentReply(reply as GuidedBundle)
      }
      onRefresh={async () => {
        await startOrResume();
      }}
    >
      <GuidedConversationLayout
        title="创建目标"
        onBack={handleBack}
        busy={busy}
        loading={booting && !draft}
        error={
          (error || turn?.status === "failed") && (
            <>
              {error || "这次处理未完成，你的消息已保留。"}{" "}
              <PressButton
                className="go-retry-btn"
                disabled={busy}
                onClick={() => void (draft ? retryChat() : startOrResume())}
              >
                {draft && (turn?.status === "failed" || failedRequest)
                  ? "重试这条消息"
                  : "重新加载"}
              </PressButton>
            </>
          )
        }
        notice={softNotice}
        headerAction={
          <PressButton
            className="go-icon-btn"
            aria-label="学习设置"
            disabled={busy || !draft}
            onClick={() => setSettingsOpen(true)}
          >
            <UIIcon name="settings" />
          </PressButton>
        }
        footer={
          draft && (
            <>
              <SuggestionChips
                draft={draft}
                disabled={busy}
                onSend={(text) => void sendChat(text).catch(() => {})}
              />
              <ChatInput
                key={draft.id}
                storageKey={goalMemoryKey(draft.id, "input")}
                initialText={topic ? `我想学习${topic}` : ""}
                disabled={busy}
                onSend={sendChat}
              />
            </>
          )
        }
        overlays={
          <>
            {settingsOpen && draft && (
              <LearningSettingsSheet
                ownerId={draft.id}
                minutes={draft.daily_minutes}
                preferences={draft.preferences}
                busy={
                  chatSending ||
                  turn?.status === "running" ||
                  attachmentBusy ||
                  (actionPending !== null &&
                    actionPending !== "minutes" &&
                    actionPending !== "prefs")
                }
                onMinutes={(minutes) => pickMinutes(minutes, true)}
                onPreferences={savePreferences}
                onRestart={() => {
                  setSettingsOpen(false);
                  setRestartOpen(true);
                }}
                onClose={() => setSettingsOpen(false)}
              />
            )}
            <AlertDialog
              open={restartOpen}
              title="放弃当前方案？"
              description="当前对话和未创建的方案将被清除。"
              confirmText="重新开始"
              cancelText="继续当前"
              variant="danger"
              onConfirm={() => void handleRestart()}
              onCancel={() => setRestartOpen(false)}
            />
          </>
        }
      >
        <GuideHint id="preferences" title="学习偏好" enabled={!!draft && !busy && !error}>
          可以告诉 AI 你的基础、目标和偏好，用于规划学习与生成内容。
        </GuideHint>
        {draft && (
          <GuidedMessageList
            draft={draft}
            messages={messages}
            chatSending={chatSending || turn?.status === "running"}
            aiTurnPending={aiTurnPending || attachmentBusy}
            busy={busy}
            committing={actionPending === "commit"}
            onPickDepth={pickDepth}
            onPickMinutes={async (minutes) => {
              await pickMinutes(minutes);
            }}
            onPickQuestionCount={pickQuestionCount}
            onKpNote={saveKpNote}
            onRetry={retryGeneration}
            onCommit={handleCommit}
            onSaveLearningMode={async (mode) => {
              if (!(await saveLearningMode(mode))) throw new Error("学习顺序未保存，请重试。");
            }}
            onSavePreferences={async (prefs) => {
              if (!(await savePreferences(prefs)))
                throw new Error("偏好未保存，请重试。输入已保留。");
            }}
          />
        )}
      </GuidedConversationLayout>
    </ChatAttachmentProvider>
  );
};

/** 新建和已有目标都从同一个对话页进入，只切换数据及工具权限。 */
const CreateOutlineGuided: FC = () => {
  const { id } = useParams();
  return id ? <ExistingOutlineConversation key={id} outlineId={id} /> : <NewOutlineConversation />;
};

export default CreateOutlineGuided;
