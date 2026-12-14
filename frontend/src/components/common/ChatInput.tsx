/** Shared text/hold-to-dictate composer for every text AI conversation. */
import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type PointerEvent,
  type RefObject,
} from "react";
import { IconSend } from "@/components/guided/icons";
import PressButton from "@/components/ui/PressButton";
import UIIcon from "@/components/ui/UIIcon";
import { useSpeechInput } from "@/hooks/useSpeechInput";
import { useToastStore } from "@/stores/toast";
import { useChatAttachments } from "./chatAttachmentContext";
import { AttachmentShelf } from "./ChatAttachments";
import { materialReferencePrefix } from "@/utils/materialReference";
import { readGoalMemory, writeGoalMemory } from "@/utils/goalConversationMemory";
import AIGeneratedNotice from "./AIGeneratedNotice";

interface ChatInputProps {
  /** Return false when the caller has reported a failure and the draft should stay available. */
  onSend: (message: string) => void | false | Promise<void | false>;
  onStartTyping?: () => void;
  onFocus?: () => void;
  disabled?: boolean;
  sendDisabled?: boolean;
  placeholder?: string;
  maxLength?: number;
  initialText?: string;
  value?: string;
  onValueChange?: (value: string) => void;
  inputRef?: RefObject<HTMLTextAreaElement | null>;
  dataGuide?: string;
  storageKey?: string;
  /** Host page already carries its own provenance notice (e.g. the session footer). */
  hideNotice?: boolean;
}
interface Gesture {
  id: number;
  x: number;
  y: number;
  kind: "pending" | "moved" | "recording";
  cancel: boolean;
  input: boolean;
  target: HTMLDivElement;
}
export default function ChatInput({
  onSend,
  onStartTyping,
  onFocus,
  disabled = false,
  sendDisabled = false,
  placeholder,
  maxLength = 2000,
  initialText = "",
  value,
  onValueChange,
  inputRef,
  dataGuide,
  storageKey,
  hideNotice = false,
}: ChatInputProps) {
  const [draft, setDraft] = useState(() =>
    storageKey ? readGoalMemory(storageKey, initialText) : initialText,
  );
  const [focused, setFocused] = useState(false);
  const [touching, setTouching] = useState(false);
  const [canceling, setCanceling] = useState(false);
  const localRef = useRef<HTMLTextAreaElement>(null);
  const sent = useRef(false);
  const gesture = useRef<Gesture | null>(null);
  const keyboardRecording = useRef(false);
  const holdTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const blockClickUntil = useRef(0);
  const attachments = useChatAttachments();
  const text = value ?? draft;
  const textRef = useRef(text);
  useLayoutEffect(() => {
    textRef.current = text;
  }, [text]);
  const sourcePrefix = materialReferencePrefix(attachments?.reference);
  const messageLimit = Math.max(0, maxLength - sourcePrefix.length);
  const contextKey = `${storageKey ?? ""}:${JSON.stringify(attachments?.reference ?? null)}`;
  const locked = disabled || !!attachments?.busy;
  const effectivePlaceholder = attachments?.reference
    ? attachments.reference.intent === "revise"
      ? "描述需要修订的内容…"
      : "你想了解这段的什么？"
    : locked && placeholder
      ? placeholder
      : focused
        ? "输入内容……"
        : "输入或按住说话";
  async function dispatch(message: string) {
    if (await attachments?.sendReference(message)) return;
    if ((await onSend(sourcePrefix + message)) === false) return false;
    attachments?.setReference(null);
  }
  useEffect(() => {
    if (!attachments?.reference) return;
    const frame = requestAnimationFrame(() => localRef.current?.focus());
    return () => cancelAnimationFrame(frame);
  }, [attachments?.reference]);
  useEffect(() => {
    if (storageKey) writeGoalMemory(storageKey, text);
  }, [storageKey, text]);
  const setText = (next: string) => {
    sent.current = false;
    textRef.current = next;
    if (onValueChange) onValueChange(next);
    else setDraft(next);
  };
  const appendSpeech = (message: string) => {
    const current = textRef.current;
    const next = current ? `${current}${current.endsWith("\n") ? "" : "\n"}${message}` : message;
    setText(next);
    onStartTyping?.();
    if (next.length > messageLimit) useToastStore.getState().showToast("内容过长，请编辑后发送");
  };
  const speech = useSpeechInput({
    disabled: locked,
    contextKey,
    onResult: appendSpeech,
    onRecover: appendSpeech,
  });
  const busy = ["preparing", "recording", "transcribing"].includes(speech.phase);
  // Keep the non-editable press surface mounted throughout a held recording.
  // Android can select a textarea placeholder through a transparent overlay.
  const idlePrompt = !text && !focused && !locked;
  const idleInput = idlePrompt && !busy;
  useEffect(() => {
    if (speech.phase === "error" && speech.error) useToastStore.getState().showToast(speech.error);
  }, [speech.phase, speech.error]);
  useLayoutEffect(() => {
    const el = localRef.current;
    if (!el) return;
    // A wrapped placeholder can increase scrollHeight even with an empty draft.
    el.style.height = "";
    if (!text) return;
    const max = Number.parseFloat(getComputedStyle(el).maxHeight) || 120;
    const borderHeight = el.offsetHeight - el.clientHeight;
    el.style.height = `${Math.min(el.scrollHeight + borderHeight, max)}px`;
  }, [text]);
  function resetGesture() {
    clearTimeout(holdTimer.current);
    const current = gesture.current;
    gesture.current = null;
    keyboardRecording.current = false;
    if (current?.target.hasPointerCapture(current.id))
      current.target.releasePointerCapture(current.id);
    setTouching(false);
    setCanceling(false);
  }
  useEffect(() => {
    const hidden = () => {
      if (document.hidden) resetGesture();
    };
    document.addEventListener("visibilitychange", hidden);
    window.addEventListener("blur", resetGesture);
    window.addEventListener("pagehide", resetGesture);
    const timer = setTimeout(resetGesture, 0);
    return () => {
      clearTimeout(timer);
      clearTimeout(holdTimer.current);
      // A late timer must not start recording after its composer has gone away.
      gesture.current = null;
      document.removeEventListener("visibilitychange", hidden);
      window.removeEventListener("blur", resetGesture);
      window.removeEventListener("pagehide", resetGesture);
    };
  }, [locked, contextKey]);
  async function send() {
    const message = text.trim();
    if (!message || message.length > messageLimit || locked || sendDisabled || sent.current || busy)
      return;
    sent.current = true;
    // Clear optimistically so the composer returns to one line while the round
    // runs; a failed send restores the draft so nothing is lost.
    textRef.current = "";
    if (onValueChange) onValueChange("");
    else setDraft("");
    const restore = () => {
      sent.current = false;
      textRef.current = message;
      if (onValueChange) onValueChange(message);
      else setDraft(message);
    };
    try {
      if ((await dispatch(message)) === false) {
        restore();
        return;
      }
    } catch (error) {
      restore();
      useToastStore
        .getState()
        .showToast(error instanceof Error ? error.message : "暂时未发送，请重试");
    }
  }
  function pointerDown(event: PointerEvent<HTMLDivElement>) {
    if (!event.isPrimary || event.button > 0 || locked || busy || gesture.current) return;
    const target = event.target as HTMLElement;
    const input = !!target.closest(".chat-idle-press");
    if (!input && !target.closest(".chat-mic-btn")) return;
    if (input && !idleInput) return;
    // Focus only on a short release, never before the hold has been classified.
    event.preventDefault();
    const current: Gesture = {
      id: event.pointerId,
      x: event.clientX,
      y: event.clientY,
      kind: "pending",
      cancel: false,
      input,
      target: event.currentTarget,
    };
    gesture.current = current;
    event.currentTarget.setPointerCapture(event.pointerId);
    setTouching(true);
    holdTimer.current = setTimeout(() => {
      if (gesture.current !== current || current.kind !== "pending") return;
      if (current.input && (textRef.current || document.activeElement === localRef.current)) {
        resetGesture();
        return;
      }
      current.kind = "recording";
      void speech.start();
    }, 400);
  }
  function pointerMove(event: PointerEvent<HTMLDivElement>) {
    const current = gesture.current;
    if (!current || current.id !== event.pointerId) return;
    const dx = event.clientX - current.x;
    const dy = event.clientY - current.y;
    if (current.kind === "recording") {
      current.cancel = dy < -48;
      setCanceling(current.cancel);
    } else if (current.kind === "pending" && Math.hypot(dx, dy) > 12) {
      clearTimeout(holdTimer.current);
      current.kind = "moved";
      setTouching(false);
    }
  }
  function pointerEnd(event: PointerEvent<HTMLDivElement>, cancelled = false) {
    const current = gesture.current;
    if (!current || current.id !== event.pointerId) return;
    resetGesture();
    blockClickUntil.current = performance.now() + 350;
    if (current.kind === "recording") {
      if (cancelled || current.cancel || locked) speech.cancel();
      else void speech.finish();
    } else if (current.kind === "pending" && !cancelled && current.input && !locked) {
      localRef.current?.focus();
    }
  }
  const voiceTitle = canceling
    ? "松开取消"
    : speech.phase === "preparing"
      ? "准备录音…"
      : speech.phase === "transcribing"
        ? "正在识别…"
        : "松开完成";
  const voiceHint = canceling
    ? "下移继续"
    : speech.phase === "preparing"
      ? "请等待录音提示"
      : speech.phase === "recording"
        ? speech.limited
          ? "已达60秒，松开完成"
          : "上滑取消"
        : "识别后填入输入框";
  return (
    <div className="chat-composer" data-swipe-ignore data-speech-phase={speech.phase}>
      <AttachmentShelf maxLength={maxLength} />
      <div className="chat-input-area">
        {attachments && (
          <PressButton
            className="chat-attach-btn"
            aria-label="添加资料"
            aria-haspopup="dialog"
            disabled={locked || busy || attachments.loading}
            onClick={() => attachments.addMaterials()}
          >
            <UIIcon name="plus" width="22" height="22" />
          </PressButton>
        )}
        <div className="chat-text-panel">
          <div
            className="chat-text-capsule"
            data-pressed={touching && !busy}
            onContextMenu={(event) => {
              if (idlePrompt || busy) event.preventDefault();
            }}
            onPointerDown={pointerDown}
            onPointerMove={pointerMove}
            onPointerUp={(event) => pointerEnd(event)}
            onPointerCancel={(event) => pointerEnd(event, true)}
            onLostPointerCapture={(event) => {
              if (event.target === event.currentTarget) pointerEnd(event, true);
            }}
            onClickCapture={(event) => {
              if (performance.now() < blockClickUntil.current) {
                event.preventDefault();
                event.stopPropagation();
              }
            }}
            onKeyDown={(event) => {
              if (event.key === "Escape") {
                resetGesture();
                speech.cancel();
              }
            }}
          >
            <textarea
              ref={(el) => {
                localRef.current = el;
                if (inputRef) inputRef.current = el;
              }}
              data-guide={dataGuide}
              className="chat-input"
              aria-label={idlePrompt ? effectivePlaceholder : "输入内容"}
              value={text}
              onChange={(event) => {
                setText(event.target.value);
                if (event.target.value.trim()) onStartTyping?.();
              }}
              onFocus={() => {
                setFocused(true);
                onFocus?.();
              }}
              onBlur={() => setFocused(false)}
              enterKeyHint="enter"
              placeholder={idlePrompt ? "" : effectivePlaceholder}
              data-press-surface={idlePrompt || busy}
              rows={1}
              maxLength={messageLimit}
              disabled={locked}
              readOnly={busy}
            />
            {idlePrompt && (
              <div className="chat-idle-press" aria-hidden="true">
                <span>{effectivePlaceholder}</span>
              </div>
            )}
            <button
              type="button"
              className="chat-mic-btn"
              aria-label={busy ? "完成语音输入" : "语音输入，按住说话"}
              disabled={locked || speech.phase === "transcribing"}
              data-pressed={touching}
              onContextMenu={(event) => event.preventDefault()}
              onKeyDown={(event) => {
                if (event.key === " " || event.key === "Enter") {
                  event.preventDefault();
                  if (!event.repeat && !keyboardRecording.current) {
                    keyboardRecording.current = true;
                    void speech.start();
                  }
                }
              }}
              onKeyUp={(event) => {
                if (event.key === " " || event.key === "Enter") {
                  event.preventDefault();
                  blockClickUntil.current = performance.now() + 350;
                  if (keyboardRecording.current) {
                    keyboardRecording.current = false;
                    void speech.finish();
                  }
                }
              }}
              onBlur={() => {
                if (
                  keyboardRecording.current ||
                  (!gesture.current && ["preparing", "recording"].includes(speech.phase))
                ) {
                  keyboardRecording.current = false;
                  speech.cancel();
                }
              }}
              onClick={(event) => {
                // Screen readers can activate a button without a pointer or held key.
                if (event.detail !== 0) return;
                if (speech.phase === "recording") void speech.finish();
                else if (speech.phase === "preparing") speech.cancel();
                else void speech.start();
              }}
            >
              <UIIcon name="microphone" width="20" height="20" />
            </button>
            {busy && (
              <div className="chat-voice-feedback" data-canceling={canceling} role="status">
                <span className="chat-voice-title">{voiceTitle}</span>
                <span className="chat-voice-hint">{voiceHint}</span>
              </div>
            )}
          </div>
          <PressButton
            className="chat-send-btn"
            aria-label="发送"
            onClick={send}
            disabled={
              locked || sendDisabled || busy || !text.trim() || text.trim().length > messageLimit
            }
          >
            <IconSend size={19} />
          </PressButton>
        </div>
      </div>
      {!hideNotice && <AIGeneratedNotice />}
    </div>
  );
}
