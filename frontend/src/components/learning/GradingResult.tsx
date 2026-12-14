import { useSessionStore } from "@/stores/session";
import FirstAnswerHint from "./FirstAnswerHint";
import AskGuide from "@/components/onboarding/AskGuide";
import { useAskGuide, ASK_PROMPTS } from "@/hooks/useAskGuide";
import { completeGuide, useOnboardingStore } from "@/stores/onboarding";
import { useState, useEffect, useRef, useCallback } from "react";
import type { FC } from "react";
import type { GradingDetail, ExplanationStatus, DialogueMessage, Dispute } from "@/types/grading";
import type { Question, QuestionAnswer } from "@/types/session";
import { interactiveTypes } from "@/utils/questionAnswers";
import StructuredAnswerReview from "./StructuredAnswerReview";
import { toggleBookmark } from "@/services/history";
import * as gradingApi from "@/services/grading";
import { useAgentActivityText } from "@/hooks/useAgentActivity";
import { formatAnswerDisplay } from "@/utils/labels";
import MarkdownText from "@/components/MarkdownText";
import AIChatAvatar from "@/components/common/AIChatAvatar";
import StarIcon from "@/components/StarIcon";

import ChatInput from "@/components/common/ChatInput";
import {
  AttachmentBatch,
  ChatAttachmentProvider,
  PendingAttachmentMessage,
} from "@/components/common/ChatAttachments";

interface Props {
  preview?: boolean;
  revisiting?: boolean;
  question: Question;
  responseId: string;
  isCorrect: boolean;
  grading: GradingDetail | null;
  explanationStatus: ExplanationStatus;
  standardAnswer: QuestionAnswer;
  isBookmarked: boolean;
  isLastQuestion: boolean;
  collapsed: boolean;
  onToggleCollapsed: () => void;
}

const GradingResult: FC<Props> = ({
  preview = false,
  revisiting = false,
  question,
  responseId,
  isCorrect,
  grading,
  explanationStatus,
  standardAnswer,
  isBookmarked: initialBookmarked,
  collapsed,
  isLastQuestion,
  onToggleCollapsed,
}) => {
  const { question_id: questionId, type: questionType } = question;
  const structured = interactiveTypes.has(questionType);
  const cached = useSessionStore
    .getState()
    .cards.find((c) => c.question.question_id === questionId);
  const cacheView = useCallback(
    (patch: { dispute?: Dispute; explanationExpanded?: boolean; isBookmarked?: boolean }) => {
      useSessionStore.setState((s) => ({
        cards: s.cards.map((c) =>
          c.question.question_id === questionId
            ? {
                ...c,
                ...patch,
                grading:
                  c.grading && patch.isBookmarked !== undefined
                    ? { ...c.grading, is_bookmarked: patch.isBookmarked }
                    : c.grading,
              }
            : c,
        ),
        ...((s.step.type === "result" || s.step.type === "dispute") &&
        s.step.question.question_id === questionId &&
        patch.isBookmarked !== undefined
          ? {
              step: {
                ...s.step,
                grading: { ...s.step.grading, is_bookmarked: patch.isBookmarked },
              },
            }
          : {}),
      }));
    },
    [questionId],
  );
  const initialCached = useRef(cached);
  const [isBookmarked, setIsBookmarked] = useState(initialBookmarked);
  const [bookmarkLoading, setBookmarkLoading] = useState(false);

  // Chat state
  const [dispute, setDispute] = useState<Dispute | null>(cached?.dispute ?? null);
  const [dialogue, setDialogue] = useState<DialogueMessage[]>(cached?.dispute?.dialogue ?? []);
  const [chatLoading, setChatLoading] = useState(false);
  const [input, setInput] = useState("");
  const { entered, onEnter } = useAskGuide();
  const askHandled = useOnboardingStore((s) => s.handled.includes("ask"));
  const [explanationExpanded, setExplanationExpanded] = useState(
    cached?.explanationExpanded ?? false,
  );
  const [greetingReady, setGreetingReady] = useState(
    !!cached?.dispute?.dialogue.length || revisiting || preview,
  );

  const dialogueRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);

  // 追问回合进行中轮询 web 工具活动 → 三点气泡旁文案 (问候语轮无工具, 不轮询)
  const chatTurnActive = chatLoading && dialogue.length > 0;
  const activityText = useAgentActivityText(
    chatTurnActive && dispute ? () => gradingApi.getDisputeAgentActivity(dispute.id) : null,
    chatTurnActive,
  );

  // Auto-load dispute + greeting when component mounts
  useEffect(() => {
    if (preview || revisiting || initialCached.current?.dispute?.dialogue.length) return;
    let cancelled = false;

    const load = async () => {
      setChatLoading(true);
      try {
        let d = await gradingApi.getDisputeByResponse(responseId);
        if (cancelled) return;
        if (!d) {
          d = await gradingApi.createDispute(responseId);
          if (cancelled) return;
        }

        if (d.dialogue.some((m) => m.role === "user")) {
          completeGuide("ask");
          completeGuide("ask-requirements");
        }
        cacheView({ dispute: d });
        setDispute(d);
        if (d.dialogue.length > 0) {
          setDialogue(d.dialogue);
          setGreetingReady(true);
          setChatLoading(false);
        } else {
          // Generate greeting
          const updated = await gradingApi.generateGreeting(d.id);
          cacheView({ dispute: updated });
          if (cancelled) return;
          setDispute(updated);
          setDialogue(updated.dialogue);
          setGreetingReady(true);
          setChatLoading(false);
        }
      } catch {
        if (cancelled) return;
        setChatLoading(false);
        // Retry after delay
        setTimeout(() => {
          if (!cancelled) load();
        }, 3000);
      }
    };

    load();
    return () => {
      cancelled = true;
    };
  }, [responseId, preview, revisiting, cacheView]);

  // Keep the solution in view when the first greeting arrives. Only an existing
  // conversation has a later reading position to restore.
  const initialScrolled = useRef(false);
  useEffect(() => {
    if (greetingReady && !initialScrolled.current && dialogueRef.current) {
      if (dialogue.some((message) => message.role === "user")) {
        dialogueRef.current.scrollTop = dialogueRef.current.scrollHeight;
      }
      initialScrolled.current = true;
    }
  }, [greetingReady, dialogue]);

  // Auto-scroll to the latest user message after sending
  const shouldScrollToUser = useRef(false);
  useEffect(() => {
    if (shouldScrollToUser.current && dialogueRef.current) {
      shouldScrollToUser.current = false;
      const container = dialogueRef.current;
      const msgEls = container.querySelectorAll(".result-chat-msg.user, .attachment-pending");
      const lastUserMsg = msgEls[msgEls.length - 1];
      if (lastUserMsg) {
        lastUserMsg.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    }
  }, [dialogue, chatLoading]);

  const handleSend = useCallback(
    async (msg: string) => {
      const trimmed = msg.trim();
      if (!trimmed || preview || chatLoading) return;

      const userMsg: DialogueMessage = {
        role: "user",
        content: trimmed,
        timestamp: new Date().toISOString(),
      };
      shouldScrollToUser.current = true;
      setDialogue((prev) => [...prev, userMsg]);
      setChatLoading(true);

      try {
        const target =
          dispute ??
          (await gradingApi.getDisputeByResponse(responseId)) ??
          (await gradingApi.createDispute(responseId));
        setDispute(target);
        const updated = await gradingApi.chatDispute(target.id, trimmed);
        cacheView({ dispute: updated });
        completeGuide("ask-requirements");
        setDispute(updated);
        setDialogue(updated.dialogue);
      } catch (e) {
        setDialogue((prev) => prev.filter((item) => item !== userMsg));
        throw e;
      } finally {
        setChatLoading(false);
      }
    },
    [dispute, chatLoading, preview, responseId, cacheView],
  );

  const handleToggleBookmark = async () => {
    if (bookmarkLoading) return;
    setBookmarkLoading(true);
    try {
      const result = await toggleBookmark(questionId);
      setIsBookmarked(result.is_bookmarked);
      cacheView({ isBookmarked: result.is_bookmarked });
    } catch {
      // ignore
    } finally {
      setBookmarkLoading(false);
    }
  };

  const hasOffTopic = dialogue.some((msg) => msg.role === "ai" && msg.off_topic === true);
  const inputLocked = hasOffTopic;

  return (
    <ChatAttachmentProvider
      scope="dispute"
      ownerId={dispute?.id ?? null}
      disabled={preview || chatLoading || inputLocked || !greetingReady}
      onBusyChange={(busy) => {
        if (busy) shouldScrollToUser.current = true;
        setChatLoading(busy);
      }}
      onConversation={(reply) => {
        const next = reply as Dispute;
        setDispute(next);
        setDialogue(next.dialogue);
        cacheView({ dispute: next });
      }}
      onRefresh={async () => {
        if (!dispute) return;
        const next = await gradingApi.getDisputeByResponse(responseId);
        if (next) {
          setDispute(next);
          setDialogue(next.dialogue);
          cacheView({ dispute: next });
        }
      }}
    >
      <div
        data-guide-busy={chatLoading}
        className={`grading-result ${collapsed ? "collapsed" : ""} ${isCorrect ? "is-correct" : "is-incorrect"}`}
      >
        {/* Header: verdict + collapse toggle + bookmark */}
        <div className="grading-result-header">
          <div className={`verdict-badge ${isCorrect ? "correct" : "incorrect"}`}>
            <span className="verdict-icon" aria-hidden="true">
              {isCorrect ? (
                <svg
                  viewBox="0 0 24 24"
                  width="18"
                  height="18"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="3"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                >
                  <polyline points="20 6 9 17 4 12" />
                </svg>
              ) : (
                <svg
                  viewBox="0 0 24 24"
                  width="16"
                  height="16"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="3"
                  strokeLinecap="round"
                >
                  <line x1="18" y1="6" x2="6" y2="18" />
                  <line x1="6" y1="6" x2="18" y2="18" />
                </svg>
              )}
            </span>
            <span className="verdict-text">{isCorrect ? "答对了" : "答错了"}</span>
          </div>
          <div className="header-actions">
            <button
              type="button"
              className="collapse-toggle-btn"
              onClick={onToggleCollapsed}
              aria-label={collapsed ? "展开解析" : "收起解析"}
            >
              <svg
                className={`collapse-chevron${collapsed ? " up" : ""}`}
                viewBox="0 0 24 24"
                width="16"
                height="16"
                fill="none"
                stroke="currentColor"
                strokeWidth="2.4"
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              >
                <polyline points="6 9 12 15 18 9" />
              </svg>
            </button>
            <button
              type="button"
              className="bookmark-star-btn"
              disabled={bookmarkLoading}
              onClick={() => void handleToggleBookmark()}
              title={isBookmarked ? "取消收藏" : "收藏"}
            >
              <StarIcon filled={isBookmarked} />
            </button>
          </div>
        </div>

        {/* 当前题目与历史追问共享教学进度。 */}
        <AskGuide
          ready={
            !preview &&
            !collapsed &&
            !chatLoading &&
            greetingReady &&
            !inputLocked &&
            explanationStatus === "ready"
          }
          entered={entered}
          group={`result:${responseId}`}
        />
        <FirstAnswerHint
          isLastQuestion={isLastQuestion}
          group={`result:${responseId}`}
          enabled={
            !preview &&
            greetingReady &&
            !chatLoading &&
            explanationStatus === "ready" &&
            (askHandled || collapsed || inputLocked)
          }
        />

        {/* Chat dialogue area */}
        <div className="result-chat" ref={dialogueRef}>
          {/* First AI bubble: standard answer + expandable explanation */}
          <div className="result-chat-msg ai">
            <div className="result-chat-bubble answer-bubble">
              <div className={`answer-line${structured ? " answer-line-structured" : ""}`}>
                <span className="answer-label">标准答案</span>
                {structured ? (
                  <StructuredAnswerReview
                    question={question}
                    standard={standardAnswer}
                    answer={null}
                    solutionOnly
                  />
                ) : (
                  <span className={`answer-badge${questionType === "true_false" ? " pill" : ""}`}>
                    {formatAnswerDisplay(questionType, String(standardAnswer))}
                  </span>
                )}
              </div>
              {explanationStatus === "ready" && grading?.explanation && (
                <button
                  type="button"
                  className="explanation-toggle"
                  onClick={() => {
                    cacheView({ explanationExpanded: !explanationExpanded });
                    setExplanationExpanded(!explanationExpanded);
                  }}
                >
                  {explanationExpanded ? (
                    <>
                      <span>收起解析</span>
                      <svg
                        width="14"
                        height="14"
                        viewBox="0 0 24 24"
                        fill="none"
                        stroke="currentColor"
                        strokeWidth="2.5"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                      >
                        <polyline points="18 15 12 9 6 15" />
                      </svg>
                    </>
                  ) : (
                    <>
                      <span>展开查看解析</span>
                      <svg
                        width="14"
                        height="14"
                        viewBox="0 0 24 24"
                        fill="none"
                        stroke="currentColor"
                        strokeWidth="2.5"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                      >
                        <polyline points="6 9 12 15 18 9" />
                      </svg>
                    </>
                  )}
                </button>
              )}
              {explanationStatus === "failed" && (
                <div className="explanation-status-failed">暂无解析</div>
              )}
              {grading?.explanation && (
                <div className={`explanation-content ${explanationExpanded ? "expanded" : ""}`}>
                  <MarkdownText content={grading.explanation} />
                </div>
              )}
            </div>
          </div>

          {/* AI greeting */}
          {dialogue.map((msg, idx) => (
            <div
              key={idx}
              className={`result-chat-msg ${msg.role}${msg.role === "ai" ? " ai-chat-row" : ""}`}
            >
              {msg.role === "ai" && <AIChatAvatar />}
              <div className="result-chat-bubble">
                <MarkdownText content={msg.content} plainText={msg.role === "user"} />
              </div>
              <AttachmentBatch ids={msg.attachment_ids} />
            </div>
          ))}

          <PendingAttachmentMessage
            sentIds={dialogue.flatMap((message) => message.attachment_ids ?? [])}
          />
          {/* Typing indicator */}
          {chatLoading && dialogue.length > 0 && (
            <div className="result-chat-msg ai ai-chat-row">
              <AIChatAvatar />
              <div className="result-chat-bubble thinking" aria-label="思考中">
                <span />
                <span />
                <span />
                {activityText && <em className="thinking-text">{activityText}</em>}
              </div>
            </div>
          )}

          {/* Initial loading indicator */}
          {chatLoading && !greetingReady && (
            <div className="result-chat-msg ai ai-chat-row">
              <AIChatAvatar />
              <div className="result-chat-bubble thinking" aria-label="加载中">
                <span />
                <span />
                <span />
              </div>
            </div>
          )}
        </div>

        <div className="result-bottom-area">
          {/* Suggested prompts reserve space above the input, outside the chat scroller. */}
          {greetingReady && !inputLocked && dialogue.length <= 1 && (
            <div className="result-suggestions">
              {ASK_PROMPTS.map((prompt) => (
                <button
                  key={prompt}
                  type="button"
                  className="suggestion-chip"
                  onClick={() => {
                    setInput(prompt);
                    onEnter();
                    inputRef.current?.focus();
                  }}
                  disabled={chatLoading}
                >
                  {prompt}
                </button>
              ))}
            </div>
          )}

          <ChatInput
            value={input}
            onValueChange={setInput}
            inputRef={inputRef}
            dataGuide="ask"
            onFocus={onEnter}
            onSend={handleSend}
            hideNotice
            placeholder={hasOffTopic ? "对话已结束" : "有疑问？和 AI 聊聊…"}
            disabled={preview || chatLoading || inputLocked || !greetingReady}
          />
        </div>
      </div>
    </ChatAttachmentProvider>
  );
};

export default GradingResult;
