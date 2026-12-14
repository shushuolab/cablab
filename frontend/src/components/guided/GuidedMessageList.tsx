/**
 * 对话时间线 — 消息气泡 + 结构化卡片分发。
 *
 * 卡片渲染自草稿当前状态(单一数据源): 同类卡片只有最后一个实例展开,
 * 更早的折叠为存根("章节已更新, 见下方最新卡片"), 时间线保持干净。
 */

import { useEffect, useMemo, useRef, useState } from "react";
import type { FC } from "react";

import QuestionCountCard from "./QuestionCountCard";
import PressButton from "@/components/ui/PressButton";
import { goalMemoryKey, readGoalMemory, writeGoalMemory } from "@/utils/goalConversationMemory";
import ConfirmCard from "@/components/guided/ConfirmCard";
import DepthPickCard from "@/components/guided/DepthPickCard";
import { AttachmentBatch, PendingAttachmentMessage } from "@/components/common/ChatAttachments";
import { useChatAttachments } from "@/components/common/chatAttachmentContext";
import MarkdownText from "@/components/MarkdownText";
import AIChatAvatar from "@/components/common/AIChatAvatar";
import OutlineLivingCard from "@/components/guided/OutlineLivingCard";
import { useAgentActivityText } from "@/hooks/useAgentActivity";
import { getGuidedAgentActivity } from "@/services/guidedOutline";
import TimePickCard from "@/components/guided/TimePickCard";
import type {
  GuidedCardType,
  GuidedDraft,
  GuidedEditSummary,
  GuidedMessage,
} from "@/types/guidedOutline";
import type { LearningMode } from "@/types/outline";

interface Props {
  draft: GuidedDraft;
  mode?: "create" | "edit";
  editSummary?: GuidedEditSummary;
  getActivity?: () => Promise<string | null>;
  messages: GuidedMessage[];
  chatSending: boolean;
  /** 卡片动作(深度/时长/期望/偏好)触发的 AI 回应进行中 — 与 chatSending 同样显示思考气泡 */
  aiTurnPending: boolean;
  busy: boolean;
  committing: boolean;
  onPickDepth: (depthType: string) => Promise<void>;
  onPickQuestionCount?: (count: number) => Promise<void>;
  onPickMinutes: (minutes: number) => Promise<void>;
  onKpNote: (kpId: string, note: string) => Promise<void>;
  onRetry: (chapterIndex?: number) => Promise<void>;
  onCommit: () => Promise<void>;
  onSaveLearningMode?: (mode: LearningMode) => Promise<void>;
  onSavePreferences: (prefs: {
    style_tags: string[];
    style_note: string | null;
    general_notes: string[];
  }) => Promise<void>;
}

const STUB_LABELS: Record<GuidedCardType, string> = {
  question_count_pick: "查看最新首次题量",
  outline: "查看最新章节",
  confirm: "方案已更新, 见下方最新确认卡",
  depth_pick: "已完成深度选择",
  time_pick: "已完成时长选择",
  files: "文件清单已更新, 见下方最新卡片",
};

const GuidedMessageList: FC<Props> = ({
  draft,
  mode = "create",
  editSummary,
  getActivity,
  messages,
  chatSending,
  aiTurnPending,
  busy,
  committing,
  onPickDepth,
  onPickQuestionCount,
  onPickMinutes,
  onKpNote,
  onRetry,
  onCommit,
  onSaveLearningMode,
  onSavePreferences,
}) => {
  const attachments = useChatAttachments();
  const bottomRef = useRef<HTMLDivElement>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const initialScrollDone = useRef(false);
  const followLatest = useRef(true);
  const manualScroll = useRef(false);
  const previousCard = useRef("");
  const [showLatest, setShowLatest] = useState(false);
  const memoryKey = goalMemoryKey(draft.id, `scroll:${mode}`);

  // 每种卡片的最后一个实例 index(只有它渲染完整卡片)
  const lastCardIdx = useMemo(() => {
    const map = new Map<GuidedCardType, number>();
    messages.forEach((m, i) => {
      const card = m.meta?.card;
      if (card && !m.meta?.readonly) map.set(card, i);
    });
    return map;
  }, [messages]);
  const setupCard =
    mode === "create" && draft.generation_status === "completed"
      ? !draft.daily_minutes
        ? "time_pick"
        : !draft.initial_question_count
          ? "question_count_pick"
          : null
      : null;
  const canConfirm =
    draft.generation_status === "completed" &&
    (mode === "edit" || (!!draft.daily_minutes && !!draft.initial_question_count));
  const chooseMinutes = async (minutes: number) => {
    followLatest.current = true;
    manualScroll.current = false;
    await onPickMinutes(minutes);
  };
  const chooseQuestionCount = async (count: number) => {
    followLatest.current = true;
    manualScroll.current = false;
    await onPickQuestionCount?.(count);
  };

  // 新消息/新卡片时自动滚到底部(用户上翻时不打扰: 仅当已接近底部)
  const firstEditIndex =
    mode === "edit"
      ? messages.findIndex((message) => message.meta?.purpose === "edit" || !message.meta?.readonly)
      : -1;
  const aiBusy = chatSending || aiTurnPending;
  // 回合进行中轮询 web 工具活动 → 三点气泡旁文案("正在查资料"等)
  const activityText = useAgentActivityText(
    aiBusy ? (getActivity ?? (() => getGuidedAgentActivity(draft.id))) : null,
    aiBusy,
  );
  const goLatest = (preferCard = false) => {
    const container = containerRef.current;
    if (!container) return;
    const cards = container.querySelectorAll<HTMLElement>("[data-current-card]");
    const target = cards.item(cards.length - 1);
    manualScroll.current = false;
    if (preferCard && target) container.scrollTop = target.offsetTop - container.offsetTop - 8;
    else container.scrollTop = container.scrollHeight;
    followLatest.current = true;
    setShowLatest(false);
  };
  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;
    if (!initialScrollDone.current && messages.length > 0) {
      initialScrollDone.current = true;
      const saved = readGoalMemory<number | null>(memoryKey, null);
      if (saved !== null) {
        container.scrollTop = saved;
        followLatest.current = container.scrollHeight - saved - container.clientHeight < 160;
      } else goLatest(true);
      previousCard.current =
        messages.filter((m) => m.meta?.card && !m.meta.readonly).at(-1)?.id ?? "";
      setShowLatest(!followLatest.current);
      return;
    }
    const newestCard = messages.filter((m) => m.meta?.card && !m.meta.readonly).at(-1)?.id ?? "";
    const cardChanged = newestCard !== previousCard.current;
    previousCard.current = newestCard;
    if (followLatest.current) {
      if (!aiBusy) goLatest(cardChanged);
      else bottomRef.current?.scrollIntoView({ block: "end" });
    } else setShowLatest(true);
    // Position follows content changes, never an activity label update.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [messages.length, aiBusy, draft.revision, draft.generation_status]);

  return (
    <div className="go-timeline-wrap">
      <div
        className="go-timeline"
        ref={containerRef}
        onTouchMove={() => {
          manualScroll.current = true;
        }}
        onWheel={() => {
          manualScroll.current = true;
        }}
        onScroll={() => {
          const node = containerRef.current;
          if (!node) return;
          if (manualScroll.current)
            followLatest.current = node.scrollHeight - node.scrollTop - node.clientHeight < 160;
          writeGoalMemory(memoryKey, node.scrollTop);
        }}
      >
        {messages.map((msg, i) => {
          const card = msg.meta?.card;
          const readOnly = msg.meta?.readonly ?? false;
          const cardDraft = readOnly ? (msg.meta?.draft_snapshot ?? draft) : draft;
          const obsoleteConfirm =
            !readOnly && mode === "create" && card === "confirm" && !canConfirm;
          const isLastCard =
            !obsoleteConfirm && (readOnly || (card ? lastCardIdx.get(card) === i : false));
          const cardBusy = busy || readOnly;

          return (
            <div key={msg.id}>
              {mode === "edit" && i === firstEditIndex && (
                <div className="go-phase-divider">目标已创建 · 调整记录</div>
              )}
              <div className={`go-msg ${msg.role}${msg.role === "ai" ? " ai-chat-row" : ""}`}>
                {msg.role === "ai" && <AIChatAvatar />}
                <div className={`go-bubble${msg.role === "ai" ? " ai" : ""}`}>
                  <MarkdownText content={msg.content} plainText={msg.role === "user"} />
                </div>
              </div>
              {msg.role === "ai" && card && !isLastCard && !obsoleteConfirm && (
                <PressButton className="go-card go-outline-stub" onClick={() => goLatest(true)}>
                  {STUB_LABELS[card]}
                </PressButton>
              )}
              {msg.role === "ai" && card && isLastCard && (
                <div className="go-card-anchor" data-current-card={!readOnly ? card : undefined}>
                  {card === "depth_pick" && (
                    <DepthPickCard
                      draft={cardDraft}
                      onPick={async (depth) => {
                        followLatest.current = true;
                        manualScroll.current = false;
                        await onPickDepth(depth);
                      }}
                      busy={cardBusy}
                    />
                  )}
                  {card === "outline" && (
                    <OutlineLivingCard
                      draft={cardDraft}
                      readOnly={readOnly || mode === "edit"}
                      onKpNote={async (id, note) => {
                        followLatest.current = false;
                        await onKpNote(id, note);
                      }}
                      onRetry={onRetry}
                      busy={cardBusy}
                    />
                  )}
                  {card === "question_count_pick" && cardDraft.first_question_preview && (
                    <QuestionCountCard
                      draftId={cardDraft.id}
                      revision={cardDraft.revision}
                      {...cardDraft.first_question_preview}
                      disabled={cardBusy || !onPickQuestionCount}
                      onPick={chooseQuestionCount}
                    />
                  )}
                  {card === "time_pick" && (
                    <TimePickCard draft={cardDraft} onPick={chooseMinutes} busy={cardBusy} />
                  )}
                  {card === "confirm" && (
                    <ConfirmCard
                      draft={cardDraft}
                      readOnly={readOnly}
                      mode={
                        msg.meta?.purpose === "edit" || (!readOnly && mode === "edit")
                          ? "edit"
                          : "create"
                      }
                      editSummary={!readOnly ? editSummary : undefined}
                      committing={committing}
                      busy={cardBusy}
                      onCommit={onCommit}
                      onSaveLearningMode={
                        !readOnly && mode === "create" ? onSaveLearningMode : undefined
                      }
                      onSavePreferences={async (prefs) => {
                        followLatest.current = false;
                        await onSavePreferences(prefs);
                      }}
                      onKpNote={async (id, note) => {
                        followLatest.current = false;
                        await onKpNote(id, note);
                      }}
                      onRetry={onRetry}
                    />
                  )}
                </div>
              )}
              {(msg.meta?.attachment_ids?.length ||
                (msg.role === "user" && card === "files" && isLastCard)) && (
                <div className="go-card-anchor">
                  <AttachmentBatch
                    ids={msg.meta?.attachment_ids ?? cardDraft.files.map((file) => file.id)}
                  />
                </div>
              )}
            </div>
          );
        })}

        {mode === "edit" && firstEditIndex === -1 && (
          <div className="go-phase-divider">目标已创建 · 可以继续调整</div>
        )}
        {setupCard && !lastCardIdx.has(setupCard) && (
          <div className="go-card-anchor" data-current-card={setupCard}>
            {setupCard === "time_pick" ? (
              <TimePickCard draft={draft} onPick={chooseMinutes} busy={busy} />
            ) : (
              draft.first_question_preview && (
                <QuestionCountCard
                  draftId={draft.id}
                  revision={draft.revision}
                  {...draft.first_question_preview}
                  disabled={busy || !onPickQuestionCount}
                  onPick={chooseQuestionCount}
                />
              )
            )}
          </div>
        )}
        {canConfirm &&
          attachments?.workspace?.dirty &&
          !messages.some((m) => m.meta?.card === "confirm" && !m.meta.readonly) && (
            <div className="go-card-anchor" data-current-card="confirm">
              <ConfirmCard
                draft={draft}
                mode={mode}
                editSummary={editSummary}
                committing={committing}
                busy={busy}
                onCommit={onCommit}
                onSaveLearningMode={mode === "create" ? onSaveLearningMode : undefined}
                onSavePreferences={onSavePreferences}
                onKpNote={onKpNote}
                onRetry={onRetry}
              />
            </div>
          )}
        <PendingAttachmentMessage
          sentIds={messages.flatMap((message) => message.meta?.attachment_ids ?? [])}
        />
        {aiBusy && (
          <div className="go-msg ai ai-chat-row">
            <AIChatAvatar />
            <div className="go-bubble ai go-thinking" aria-label="思考中">
              <span />
              <span />
              <span />
              {activityText && <em className="go-thinking-text">{activityText}</em>}
            </div>
          </div>
        )}
        <div ref={bottomRef} />
      </div>
      {showLatest && (
        <PressButton className="go-latest-btn" onClick={() => goLatest()}>
          回到最新
        </PressButton>
      )}
    </div>
  );
};

export default GuidedMessageList;
