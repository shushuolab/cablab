import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createUuid } from "@/utils/uuid";
import ChatInput from "@/components/common/ChatInput";
import {
  ChatAttachmentProvider,
  AttachmentBatch,
  PendingAttachmentMessage,
  ChatMaterialsButton,
} from "@/components/common/ChatAttachments";
import { useChatAttachments } from "@/components/common/chatAttachmentContext";
import AIChatAvatar from "@/components/common/AIChatAvatar";
import MarkdownText from "@/components/MarkdownText";
import PressButton from "@/components/ui/PressButton";
import { onBackPress } from "@/utils/backIntercept";
import { AppError } from "@/services/api";
import { getLessonChat, sendLessonChat } from "@/services/lessonChat";
import type { LessonChatResult, LessonChatTurn } from "@/services/lessonChat";
import { getPlayerTime, useLessonPlayerStore } from "@/stores/lessonPlayer";

function timeLabel(time: number) {
  return `${Math.floor(time / 60)}:${Math.floor(time % 60)
    .toString()
    .padStart(2, "0")}`;
}

function SuggestedQuestion({
  text,
  disabled,
  onSend,
}: {
  text: string;
  disabled: boolean;
  onSend: (message: string) => void;
}) {
  const attachments = useChatAttachments();
  return (
    <PressButton disabled={disabled || attachments?.busy} onClick={() => onSend(text)}>
      {text}
      <span aria-hidden="true">↗</span>
    </PressButton>
  );
}

export default function LessonChatSheet({
  lessonId,
  open,
  quote,
  onClose,
}: {
  lessonId: string;
  open: boolean;
  quote: string;
  onClose: () => void;
}) {
  const panel = useRef<HTMLElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const nearBottom = useRef(true);
  const live = useRef(true);
  const sending = useRef(false);
  const fullViewportHeight = useRef(window.innerHeight);
  const [result, setResult] = useState<LessonChatResult | null>(null);
  const [loadError, setLoadError] = useState("");
  const [loadVersion, setLoadVersion] = useState(0);
  const [draft, setDraft] = useState("");
  const [turn, setTurn] = useState<(LessonChatTurn & { quote: string }) | null>(null);
  const [pending, setPending] = useState(false);
  const [attachmentBusy, setAttachmentBusy] = useState(false);
  const [error, setError] = useState("");
  const currentTime = useLessonPlayerStore((s) => s.currentTime);
  const close = useRef(onClose);
  useEffect(() => {
    close.current = onClose;
  }, [onClose]);
  // 非模态答疑：系统返回可收起，键盘焦点仍能移动到上方播放器。
  useEffect(() => {
    if (!open) return;
    const element = panel.current;
    const player = element?.closest(".lesson-player");
    const frame = requestAnimationFrame(() => element?.focus({ preventScroll: true }));
    const unregister = onBackPress(() => {
      close.current();
      return true;
    });
    const keydown = (event: KeyboardEvent) => {
      const dialogs = document.querySelectorAll('[role="dialog"], [role="alertdialog"]');
      if (
        event.key === "Escape" &&
        !event.defaultPrevented &&
        dialogs[dialogs.length - 1] === element
      ) {
        event.preventDefault();
        close.current();
      }
    };
    document.addEventListener("keydown", keydown);
    return () => {
      cancelAnimationFrame(frame);
      unregister();
      document.removeEventListener("keydown", keydown);
      requestAnimationFrame(() =>
        player
          ?.querySelector<HTMLButtonElement>(".lesson-ask-button")
          ?.focus({ preventScroll: true }),
      );
    };
  }, [open]);
  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);
  useEffect(() => {
    if (!open || result || sending.current) return;
    let cancelled = false;
    getLessonChat(lessonId)
      .then((data) => {
        if (!cancelled) {
          setResult(data);
          setLoadError("");
        }
      })
      .catch((err: unknown) => {
        if (!cancelled)
          setLoadError(err instanceof AppError ? err.message : "对话加载失败，请重试");
      });
    return () => {
      cancelled = true;
    };
  }, [open, lessonId, result, loadVersion]);
  // 在首帧绘制前确定播放器下沿，避免先显示默认高度再回落。
  useLayoutEffect(() => {
    if (!open) return;
    const viewport = window.visualViewport;
    const player = panel.current?.closest<HTMLElement>(".lesson-player");
    const controls = player?.querySelector(".lesson-player-controls");
    const measure = () => {
      const height = viewport?.height ?? window.innerHeight;
      fullViewportHeight.current = Math.max(fullViewportHeight.current, height, window.innerHeight);
      if (player)
        player.dataset.lessonChatKeyboard = String(fullViewportHeight.current - height > 120);
      panel.current?.style.setProperty("--lesson-chat-viewport", `${height}px`);
      if (controls)
        panel.current?.style.setProperty(
          "--lesson-chat-player-bottom",
          `${controls.getBoundingClientRect().bottom + 8}px`,
        );
    };
    measure();
    viewport?.addEventListener("resize", measure);
    window.addEventListener("resize", measure);
    const observer = new ResizeObserver(measure);
    if (controls) observer.observe(controls);
    return () => {
      viewport?.removeEventListener("resize", measure);
      window.removeEventListener("resize", measure);
      observer.disconnect();
      if (player) delete player.dataset.lessonChatKeyboard;
    };
  }, [open]);
  useEffect(() => {
    if (!open || !nearBottom.current || !list.current) return;
    const container = list.current;
    const replies = container.querySelectorAll<HTMLElement>(".lesson-chat-message.ai");
    const latest = replies[replies.length - 1];
    if (latest && !pending && !attachmentBusy && !error) {
      container.scrollTop +=
        latest.getBoundingClientRect().top - container.getBoundingClientRect().top - 8;
    } else container.scrollTop = container.scrollHeight;
  }, [open, result, pending, attachmentBusy, error]);

  async function send(message: string, retry = false) {
    if (sending.current || attachmentBusy || !result || (!retry && turn)) return;
    const submitted =
      retry && turn
        ? turn
        : {
            message,
            position_seconds: getPlayerTime() ?? currentTime,
            request_id: createUuid(),
            quote,
          };
    sending.current = true;
    nearBottom.current = true;
    setTurn(submitted);
    setDraft("");
    setError("");
    setPending(true);
    try {
      const data = await sendLessonChat(lessonId, submitted);
      if (live.current) {
        setResult(data);
        setTurn(null);
      }
    } catch (err) {
      if (live.current) setError(err instanceof AppError ? err.message : "回答暂时不可用，请重试");
    } finally {
      sending.current = false;
      if (live.current) setPending(false);
    }
  }
  return (
    <ChatAttachmentProvider
      scope="lesson"
      ownerId={lessonId}
      disabled={!open || !result || pending || !!turn}
      positionSeconds={() => getPlayerTime() ?? currentTime}
      onBusyChange={(busy) => {
        nearBottom.current = true;
        setAttachmentBusy(busy);
      }}
      onConversation={(conversation) => {
        nearBottom.current = true;
        setResult(conversation as LessonChatResult);
      }}
      onRefresh={async () => {
        setResult(await getLessonChat(lessonId));
      }}
    >
      {open && (
        <div className="lesson-chat-layer">
          <section
            className="lesson-chat-sheet"
            ref={panel}
            role="dialog"
            aria-labelledby="lesson-chat-title"
            tabIndex={-1}
          >
            <div className="lesson-chat-handle" aria-hidden="true" />
            <header className="lesson-chat-header">
              <span className="lesson-chat-mark" aria-hidden="true">
                ✦
              </span>
              <div>
                <h2 id="lesson-chat-title">课程答疑</h2>
              </div>
              <ChatMaterialsButton />
              <PressButton className="lesson-chat-icon" aria-label="收起课程答疑" onClick={onClose}>
                <svg
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  width="20"
                  height="20"
                  aria-hidden="true"
                >
                  <path d="m6 9 6 6 6-6" />
                </svg>
              </PressButton>
            </header>
            <div
              className="lesson-chat-thread"
              ref={list}
              onScroll={(event) => {
                const el = event.currentTarget;
                nearBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 100;
              }}
            >
              {!result && (
                <div className="lesson-chat-loading" role="status">
                  {loadError || "正在加载对话…"}
                  {loadError && (
                    <PressButton onClick={() => setLoadVersion(loadVersion + 1)}>重试</PressButton>
                  )}
                </div>
              )}
              {result && !result.messages.length && !turn && !attachmentBusy && (
                <div className="lesson-chat-welcome">
                  {quote && (
                    <blockquote className="lesson-chat-quote">
                      <span>提问位置 · {timeLabel(currentTime)}</span>
                      <p>{quote}</p>
                    </blockquote>
                  )}
                  <p>这节课哪里还不清楚？可以直接问我。</p>
                  <div className="lesson-chat-prompts">
                    {[quote ? "这段话是什么意思？" : "帮我梳理这节课的要点", "换个例子讲讲"].map(
                      (text) => (
                        <SuggestedQuestion
                          key={text}
                          text={text}
                          disabled={pending || !!turn}
                          onSend={(message) => void send(message)}
                        />
                      ),
                    )}
                  </div>
                </div>
              )}
              {result?.messages.map((message) => (
                <div
                  className={`lesson-chat-message result-chat-msg ${message.role}${message.role === "ai" ? " ai-chat-row" : ""}`}
                  key={message.seq}
                >
                  {message.role === "ai" && <AIChatAvatar />}
                  <div className="lesson-chat-message-body result-chat-bubble">
                    {message.role === "user" && message.quote && (
                      <blockquote className="lesson-chat-quote">
                        <span>提问位置 · {timeLabel(message.position_seconds ?? 0)}</span>
                        <p>{message.quote}</p>
                      </blockquote>
                    )}
                    <MarkdownText content={message.content} plainText={message.role === "user"} />
                  </div>
                  <AttachmentBatch ids={message.attachment_ids ?? undefined} />
                </div>
              ))}
              <PendingAttachmentMessage
                sentIds={result?.messages.flatMap((message) => message.attachment_ids ?? [])}
              />
              {turn && (
                <div className="lesson-chat-message result-chat-msg user">
                  <div className="lesson-chat-message-body result-chat-bubble">
                    {turn.quote && (
                      <blockquote className="lesson-chat-quote">
                        <span>提问位置 · {timeLabel(turn.position_seconds)}</span>
                        <p>{turn.quote}</p>
                      </blockquote>
                    )}
                    <MarkdownText content={turn.message} plainText />
                  </div>
                </div>
              )}
              {(pending || attachmentBusy) && (
                <div className="lesson-chat-message result-chat-msg ai ai-chat-row" role="status">
                  <AIChatAvatar />
                  <div className="lesson-chat-thinking result-chat-bubble thinking">
                    <span aria-hidden="true" />
                    <span aria-hidden="true" />
                    <span aria-hidden="true" />
                    <em className="thinking-text">正在思考</em>
                  </div>
                </div>
              )}
              {error && (
                <div className="lesson-chat-error" role="alert">
                  <span>{error}</span>
                  <PressButton onClick={() => turn && void send(turn.message, true)}>
                    重试
                  </PressButton>
                </div>
              )}
            </div>
            <div className="lesson-chat-composer">
              <ChatInput
                value={draft}
                onValueChange={setDraft}
                onSend={(message) => void send(message)}
                disabled={!result || pending || attachmentBusy || !!turn}
                placeholder="对这节课有什么疑问？"
              />
            </div>
          </section>
        </div>
      )}
    </ChatAttachmentProvider>
  );
}
