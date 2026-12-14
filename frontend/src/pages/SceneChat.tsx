/**
 * 对答如流 (Fluent Dialogue) chat page.
 *
 * Immersive voice-based study buddy chat. Auto-selects the weakest knowledge
 * point. Style and topic are chosen in the same scene, then locked on start.
 */

import { useEffect, useRef, useState, useCallback } from "react";
import type { FC, ComponentProps } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { voiceChatClient } from "@/services/voiceChat";
import { listOutlines, getOutline, getWeakKp } from "@/services/outline";
import { useToastStore } from "@/stores/toast";
import { useLessonPlayerStore } from "@/stores/lessonPlayer";
import type { WeakKp } from "@/services/outline";
import type { OutlineSummary, KnowledgePoint } from "@/types/outline";
import AlertDialog from "@/components/AlertDialog";
import BottomSheet from "@/components/ui/BottomSheet";
import UIIcon from "@/components/ui/UIIcon";
import AIGeneratedNotice from "@/components/common/AIGeneratedNotice";
import RecordingStatus from "@/components/scene/RecordingStatus";
import VoiceCaptions from "@/components/scene/VoiceCaptions";
import ConversationMascot from "@/components/scene/ConversationMascot";
import { DIALOGUE_LIGHTING } from "@/components/scene/dialogueLighting";
import { useDialoguePeriod } from "@/components/scene/useDialoguePeriod";
import {
  DIALOGUE_STYLES,
  dialogueOpening,
  type DialogueStyle,
} from "@/components/scene/dialogueStyles";
import { useMascotStore } from "@/stores/mascot";
import { upsertTimedSentence } from "@/utils/speechTimeline";
import type { TimedSentence } from "@/utils/speechTimeline";
import { usePressFeedback } from "@/hooks/usePressFeedback";

/* ------------------------------------------------------------------ */
/*  Recording controls                                                */
/* ------------------------------------------------------------------ */

/** 按住说话最长录音时长：到时自动发送（微信按住说话同款行为）。 */
const MAX_RECORD_MS = 60_000;

/** Shared feedback for controls, including scroll cancellation in sheets. */
const ChatButton = ({ onClick, ...props }: ComponentProps<"button">) => {
  const press = usePressFeedback();
  return (
    <button
      type="button"
      {...props}
      {...press.props}
      onClick={(event) => {
        if (!press.shouldCancel(event)) onClick?.(event);
      }}
    />
  );
};

interface ChatMessage {
  id: number;
  role: "user" | "assistant";
  text: string;
  audioUrl?: string;
}

const STYLE_STORAGE_KEY = "scene_chat_style";

/* ------------------------------------------------------------------ */
/*  Voice Button — release-to-send, swipe-up-to-cancel             */
/* ------------------------------------------------------------------ */

interface VoiceButtonProps {
  onPressStart: () => void;
  onPressSend: () => void;
  onPressCancel: () => void;
  /** 上滑进入/离开取消区时回调（仅状态翻转时触发） */
  onSwipeChange: (armed: boolean) => void;
  isRecording: boolean;
  disabled: boolean;
}

/** 上滑多少像素进入取消区 */
const SWIPE_THRESHOLD = 80;
/** 下滑到多少像素以下离开取消区（与触发阈值形成回滞带，避免边界抖动） */
const SWIPE_DISARM = 60;

const VoiceButton: FC<VoiceButtonProps> = ({
  onPressStart,
  onPressSend,
  onPressCancel,
  onSwipeChange,
  isRecording,
  disabled,
}) => {
  const btnRef = useRef<HTMLButtonElement>(null);
  const touchStartY = useRef(0);
  const pressActiveRef = useRef(false);
  const swipeCanceledRef = useRef(false);
  const [swipeCanceled, setSwipeCanceled] = useState(false);

  // Store callbacks in refs so the native event handlers never go stale
  const callbacksRef = useRef({
    onPressStart,
    onPressSend,
    onPressCancel,
    onSwipeChange,
    disabled,
  });

  useEffect(() => {
    callbacksRef.current = { onPressStart, onPressSend, onPressCancel, onSwipeChange, disabled };
  });

  useEffect(() => {
    const btn = btnRef.current;
    if (!btn) return;

    const pressStart = (clientY: number) => {
      const { disabled: dis, onPressStart: onStart, onSwipeChange: onSwipe } = callbacksRef.current;
      if (dis || pressActiveRef.current) return;
      pressActiveRef.current = true;
      swipeCanceledRef.current = false;
      setSwipeCanceled(false);
      onSwipe(false);
      touchStartY.current = clientY;
      onStart();
    };

    const pressMove = (clientY: number) => {
      if (!pressActiveRef.current) return;
      const deltaY = touchStartY.current - clientY;
      // 回滞判定：>= SWIPE_THRESHOLD 进入取消区，< SWIPE_DISARM 才离开
      let armed = swipeCanceledRef.current;
      if (armed && deltaY < SWIPE_DISARM) armed = false;
      else if (!armed && deltaY >= SWIPE_THRESHOLD) armed = true;
      if (armed !== swipeCanceledRef.current) {
        swipeCanceledRef.current = armed;
        setSwipeCanceled(armed);
        callbacksRef.current.onSwipeChange(armed);
      }
    };

    const resetSwipe = () => {
      swipeCanceledRef.current = false;
      setSwipeCanceled(false);
      callbacksRef.current.onSwipeChange(false);
    };

    const pressEnd = () => {
      if (!pressActiveRef.current) return;
      pressActiveRef.current = false;
      if (swipeCanceledRef.current) {
        callbacksRef.current.onPressCancel();
      } else {
        callbacksRef.current.onPressSend();
      }
      resetSwipe();
    };

    // 系统打断的触摸（来电/通知栏/手势）：按取消处理，避免状态悬挂
    const pressAbort = () => {
      if (!pressActiveRef.current) return;
      pressActiveRef.current = false;
      resetSwipe();
      callbacksRef.current.onPressCancel();
    };

    const handleTouchStart = (e: TouchEvent) => {
      e.preventDefault();
      if (e.touches.length !== 1) {
        pressAbort();
        return;
      }
      pressStart(e.touches[0]!.clientY);
    };
    const handleTouchMove = (e: TouchEvent) => {
      e.preventDefault();
      if (e.touches.length !== 1) {
        pressAbort();
        return;
      }
      pressMove(e.touches[0]!.clientY);
    };
    const handleTouchEnd = (e: TouchEvent) => {
      e.preventDefault();
      pressEnd();
    };
    const handleTouchCancel = () => pressAbort();
    const handleMouseDown = (e: MouseEvent) => {
      if (e.button !== 0) return;
      e.preventDefault();
      pressStart(e.clientY);
    };
    const handleMouseMove = (e: MouseEvent) => pressMove(e.clientY);
    const handleMouseUp = () => pressEnd();
    // 鼠标拖出按钮 = 取消（仅按压中生效）
    const handleMouseLeave = () => pressAbort();
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.key === " " || e.key === "Enter") && !e.repeat) {
        e.preventDefault();
        pressStart(0);
      }
    };
    const handleKeyUp = (e: KeyboardEvent) => {
      if (e.key === " " || e.key === "Enter") {
        e.preventDefault();
        pressEnd();
      }
    };
    const handleVisibility = () => {
      if (document.hidden) pressAbort();
    };

    btn.addEventListener("touchstart", handleTouchStart, { passive: false });
    btn.addEventListener("touchmove", handleTouchMove, { passive: false });
    btn.addEventListener("touchend", handleTouchEnd, { passive: false });
    btn.addEventListener("touchcancel", handleTouchCancel);
    btn.addEventListener("mousedown", handleMouseDown);
    btn.addEventListener("mousemove", handleMouseMove);
    btn.addEventListener("mouseup", handleMouseUp);
    btn.addEventListener("mouseleave", handleMouseLeave);
    btn.addEventListener("keydown", handleKeyDown);
    btn.addEventListener("keyup", handleKeyUp);
    btn.addEventListener("blur", pressAbort);
    window.addEventListener("blur", pressAbort);
    document.addEventListener("visibilitychange", handleVisibility);

    return () => {
      btn.removeEventListener("touchstart", handleTouchStart);
      btn.removeEventListener("touchmove", handleTouchMove);
      btn.removeEventListener("touchend", handleTouchEnd);
      btn.removeEventListener("touchcancel", handleTouchCancel);
      btn.removeEventListener("mousedown", handleMouseDown);
      btn.removeEventListener("mousemove", handleMouseMove);
      btn.removeEventListener("mouseup", handleMouseUp);
      btn.removeEventListener("mouseleave", handleMouseLeave);
      btn.removeEventListener("keydown", handleKeyDown);
      btn.removeEventListener("keyup", handleKeyUp);
      btn.removeEventListener("blur", pressAbort);
      window.removeEventListener("blur", pressAbort);
      document.removeEventListener("visibilitychange", handleVisibility);
    };
  }, []); // empty deps — handlers read from refs, never go stale

  useEffect(() => {
    if (!isRecording) {
      pressActiveRef.current = false;
      swipeCanceledRef.current = false;
    }
  }, [isRecording]);

  return (
    <div
      className={`voice-btn-wrap ${isRecording ? "recording" : ""} ${disabled ? "disabled" : ""}`}
    >
      <button
        ref={btnRef}
        type="button"
        className={`send-btn ${isRecording ? (swipeCanceled ? "canceling" : "recording") : ""}`}
        disabled={disabled}
        aria-label={isRecording ? (swipeCanceled ? "松开取消" : "松开发送") : "按住说话"}
      >
        <svg
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          width="20"
          height="20"
          className="send-btn-icon"
        >
          <path d="M12 18.75a6 6 0 0 0 6-6v-1.5m-6 7.5a6 6 0 0 1-6-6v-1.5m6 7.5v3.75m-3.75 0h7.5M12 15.75a3 3 0 0 1-3-3V4.5a3 3 0 1 1 6 0v8.25a3 3 0 0 1-3 3Z" />
        </svg>
        <span className="send-btn-label">
          {isRecording ? (swipeCanceled ? "松开取消" : "松开发送") : "按住说话"}
        </span>
      </button>
    </div>
  );
};

/* ------------------------------------------------------------------ */
/*  KP Selector Sheet                                              */
/* ------------------------------------------------------------------ */

interface KpDropdownProps {
  currentKpId: string | null;
  onSelect: (outlineId: string, outlineDomain: string, kp: KnowledgePoint) => void;
  onClose: () => void;
}

const KpDropdown: FC<KpDropdownProps> = ({ currentKpId, onSelect, onClose }) => {
  const [outlines, setOutlines] = useState<OutlineSummary[]>([]);
  const [kpMap, setKpMap] = useState<Record<string, KnowledgePoint[]>>({});
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const list = await listOutlines();
        const active = list.filter((o) => o.status === "active");
        if (cancelled) return;
        setOutlines(active);

        const map: Record<string, KnowledgePoint[]> = {};
        await Promise.all(
          active.map(async (o) => {
            const detail = await getOutline(o.id);
            map[o.id] = detail.knowledge_points;
          }),
        );
        if (cancelled) return;
        setKpMap(map);
      } catch {
        if (!cancelled) setError(true);
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  const masteryIcon = (tag: string) => {
    if (tag === "mastered") return <span className="kp-badge mastered" />;
    if (tag === "partial") return <span className="kp-badge partial" />;
    return <span className="kp-badge unknown" />;
  };

  return (
    <BottomSheet title="选择知识点" onClose={onClose} className="flow-sheet">
      <div className="kp-dropdown">
        {loading ? (
          <div className="kp-dropdown-loading">加载中...</div>
        ) : error ? (
          <p className="kp-dropdown-empty">知识点加载失败，请关闭后重试</p>
        ) : outlines.length === 0 ? (
          <div className="kp-dropdown-empty">暂无活跃目标</div>
        ) : (
          outlines.map((outline) => {
            const kps = kpMap[outline.id] || [];
            const isExpanded = expandedId === outline.id;
            return (
              <div key={outline.id} className="kp-dropdown-section">
                <ChatButton
                  aria-expanded={isExpanded}
                  className="kp-dropdown-outline"
                  onClick={() => setExpandedId(isExpanded ? null : outline.id)}
                >
                  <span className="kp-dropdown-outline-name">{outline.domain}</span>
                  <svg
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="2"
                    width="14"
                    height="14"
                    className={`kp-dropdown-chevron ${isExpanded ? "expanded" : ""}`}
                  >
                    <path d="M6 9l6 6 6-6" />
                  </svg>
                </ChatButton>
                {isExpanded && (
                  <div className="kp-dropdown-items">
                    {kps.map((kp) => (
                      <ChatButton
                        aria-pressed={kp.id === currentKpId}
                        key={kp.id}
                        className={`kp-dropdown-item ${kp.id === currentKpId ? "active" : ""}`}
                        onClick={() => {
                          onSelect(outline.id, outline.domain, kp);
                          onClose();
                        }}
                      >
                        {masteryIcon(kp.mastery_tag)}
                        <span className="kp-dropdown-item-title">{kp.title}</span>
                      </ChatButton>
                    ))}
                  </div>
                )}
              </div>
            );
          })
        )}
      </div>
    </BottomSheet>
  );
};

/* ------------------------------------------------------------------ */
/*  Main SceneChat component                                          */
/* ------------------------------------------------------------------ */

const SceneChat: FC = () => {
  const period = useDialoguePeriod();
  const location = useLocation();
  const weakKpFromNav = (location.state as { weakKp?: WeakKp } | null)?.weakKp ?? null;
  const selectedMascot = useMascotStore((state) => state.selected);
  const [started, setStarted] = useState(false);
  const startedRef = useRef(false);
  const topicPickedRef = useRef(false);
  const [selectedStyle, setSelectedStyle] = useState<DialogueStyle>(() =>
    localStorage.getItem(STYLE_STORAGE_KEY) === "mentor" ? "mentor" : "buddy",
  );
  const [showTranscript, setShowTranscript] = useState(false);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [connected, setConnected] = useState(false);
  const [topicLoading, setTopicLoading] = useState(!weakKpFromNav);
  const [topicError, setTopicError] = useState(false);
  const [recordStartedAt, setRecordStartedAt] = useState<number | null>(null);
  const [replayingId, setReplayingId] = useState<number | null>(null);
  const messageIdRef = useRef(0);
  const replayRef = useRef<HTMLAudioElement | null>(null);
  const releasePlaybackRef = useRef<() => void>(() => {});
  const recordPendingRef = useRef(false);
  const recordingGenerationRef = useRef(0);
  const [tutorState, setTutorState] = useState<"idle" | "thinking" | "speaking">("idle");
  const [audioPlaying, setAudioPlaying] = useState(false);
  const [captionReplyId, setCaptionReplyId] = useState(0);
  const [displayText, setDisplayText] = useState("");
  const [subtitles, setSubtitles] = useState<TimedSentence[]>([]);
  const playbackTimeRef = useRef<() => number | null>(() => null);
  const getPlaybackTime = useCallback(() => playbackTimeRef.current(), []);
  const [isRecording, setIsRecording] = useState(false);
  /** 上滑取消状态与按钮、中央聆听反馈同步。 */
  const [cancelArmed, setCancelArmed] = useState(false);
  const [wsDisconnected, setWsDisconnected] = useState(false);
  const navigate = useNavigate();

  // KP state — initialized from navigation state (pre-fetched in SceneHub)
  const [currentKp, setCurrentKp] = useState<WeakKp | null>(weakKpFromNav);
  const [showKpDropdown, setShowKpDropdown] = useState(false);

  const showToast = useToastStore((s) => s.showToast);

  const selectStyle = (style: DialogueStyle) => {
    if (startedRef.current) return;
    localStorage.setItem(STYLE_STORAGE_KEY, style);
    setSelectedStyle(style);
  };

  const starting = useRef(false);
  const beginConversation = async () => {
    if (startedRef.current || !currentKp) return;
    if (starting.current) return;
    starting.current = true;
    try {
      startedRef.current = true;
      setShowKpDropdown(false);
      setStarted(true);
    } catch (e) {
      showToast(e instanceof Error ? e.message : "暂时无法开始对话");
    } finally {
      starting.current = false;
    }
  };

  /** 发送音频后的响应超时保护：后端长时间无任何回音时弱提醒并复位，避免永久卡死 */
  const responseTimerRef = useRef<number | null>(null);
  /** 单回合防重入守卫：序列化"到时自动发送 ↔ 松手"、取消后迟到的松手等竞态 */
  const voiceTurnActiveRef = useRef(false);

  const clearResponseTimer = useCallback(() => {
    if (responseTimerRef.current) {
      window.clearTimeout(responseTimerRef.current);
      responseTimerRef.current = null;
    }
  }, []);

  const armResponseTimer = useCallback(() => {
    clearResponseTimer();
    responseTimerRef.current = window.setTimeout(() => {
      responseTimerRef.current = null;
      releasePlaybackRef.current();
      setConnected(false);
      setTutorState("idle");
      setWsDisconnected(true);
    }, 45000);
  }, [clearResponseTimer]);

  // A direct link or refresh has no navigation state; recover the suggested topic.
  useEffect(() => {
    if (weakKpFromNav) return;
    let cancelled = false;
    getWeakKp()
      .then((kp) => {
        if (!cancelled) {
          if (!topicPickedRef.current && !startedRef.current) setCurrentKp(kp);
          setTopicLoading(false);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setTopicLoading(false);
          if (!topicPickedRef.current && !startedRef.current) {
            setTopicError(true);
            showToast("知识点加载失败，请重新选择");
          }
        }
      });
    return () => {
      cancelled = true;
    };
  }, [weakKpFromNav, showToast]);

  // 进入语音聊天页即暂停可能在后台播放的轻松一课音频，避免两路声音重叠；
  // 用暂停而非停止，用户回到课堂播放页可从原位置继续
  useEffect(() => {
    useLessonPlayerStore.getState().pause();
  }, []);

  const stopReplay = useCallback(() => {
    if (replayRef.current) {
      replayRef.current.onended = null;
      replayRef.current.onerror = null;
      replayRef.current.pause();
      replayRef.current.src = "";
      replayRef.current = null;
    }
    setReplayingId(null);
  }, []);

  const replayMessage = (message: ChatMessage) => {
    stopReplay();
    if (replayingId === message.id || !message.audioUrl) return;
    const audio = new Audio(message.audioUrl);
    replayRef.current = audio;
    setReplayingId(message.id);
    audio.onended = stopReplay;
    audio.onerror = () => {
      stopReplay();
      showToast("播放失败，请重试");
    };
    void audio.play().catch(() => {
      if (replayRef.current !== audio) return;
      stopReplay();
      showToast("播放失败，请重试");
    });
  };

  const handleVoiceCancel = useCallback(() => {
    voiceTurnActiveRef.current = false;
    recordingGenerationRef.current += 1;
    setIsRecording(false);
    setCancelArmed(false);
    voiceChatClient.cancelRecording();
  }, []);

  useEffect(() => {
    if (!showTranscript) return;
    const body = document.querySelector(".flow-transcript .ui-sheet-body");
    if (!body) return;
    const lastUser = [...body.querySelectorAll(".flow-message.user")].at(-1);
    // Open at the latest exchange, retaining the question above its reply.
    body.scrollTop = lastUser
      ? body.scrollTop + lastUser.getBoundingClientRect().top - body.getBoundingClientRect().top
      : body.scrollHeight;
  }, [showTranscript]);

  // WebSocket voice chat connection
  useEffect(() => {
    if (!started || !currentKp) return;

    /* TTS 流式播放：MediaSource 字节流追加到单个 <audio> 连续播放，没有"段"，
       也就没有逐段起播间隙；MSE 不可用时接收完整 MP3 后播放，保证字幕使用同一时钟。 */
    const mseSupported =
      typeof MediaSource !== "undefined" && MediaSource.isTypeSupported("audio/mpeg");

    let mediaSource: MediaSource | null = null;
    let sourceBuffer: SourceBuffer | null = null;
    let streamAudio: HTMLAudioElement | null = null;
    let streamUrl: string | null = null;
    let disposed = false;
    let skipAudio = false;
    let playbackFailed = false;
    let replyId: number | null = null;
    let replyBytes: Uint8Array<ArrayBuffer>[] = [];
    const savedAudioUrls: string[] = [];
    let mseDead = false; // addSourceBuffer 运行时失败：本轮切回退路径
    let playStarted = false;
    let endPending = false;
    const appendQueue: Uint8Array<ArrayBuffer>[] = [];

    // A single complete MP3 keeps one accurate clock on browsers without MSE.
    let fallbackAudio: HTMLAudioElement | null = null;
    let completeAudioUrl: string | null = null;
    playbackTimeRef.current = () => streamAudio?.currentTime ?? fallbackAudio?.currentTime ?? null;

    const b64ToBytes = (b64: string) => {
      const bin = atob(b64);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      return bytes;
    };

    const playFallback = () => {
      if (!completeAudioUrl || fallbackAudio || skipAudio || disposed) return;
      const audio = new Audio(completeAudioUrl);
      fallbackAudio = audio;
      audio.onplaying = () => {
        if (!disposed) {
          setTutorState("speaking");
          setAudioPlaying(true);
        }
      };
      audio.onpause = audio.onwaiting = () => {
        if (!disposed) setAudioPlaying(false);
      };
      audio.onended = () => {
        if (!disposed) {
          setTutorState("idle");
          setAudioPlaying(false);
        }
      };
      audio.onerror = () => {
        if (!disposed && fallbackAudio === audio) {
          playbackFailed = true;
          setAudioPlaying(false);
          setTutorState("idle");
          showToast("语音播放失败，可在文字面板重新播放");
        }
      };
      void audio.play().catch(() => {
        audio.onerror?.(new Event("error"));
      });
    };

    const maybeEndStream = () => {
      if (
        endPending &&
        appendQueue.length === 0 &&
        sourceBuffer &&
        !sourceBuffer.updating &&
        mediaSource?.readyState === "open"
      ) {
        try {
          mediaSource.endOfStream();
        } catch {
          // 状态竞争时忽略
        }
      }
    };

    const flushAppendQueue = () => {
      if (!sourceBuffer || sourceBuffer.updating || appendQueue.length === 0) return;
      try {
        sourceBuffer.appendBuffer(appendQueue.shift()!);
      } catch {
        playbackFailed = true;
        skipAudio = true;
        const finished = endPending;
        teardownTts();
        setTutorState(finished ? "idle" : "thinking");
        showToast("语音播放失败，可在文字面板重新播放");
        return;
      }
      if (!playStarted && streamAudio) {
        playStarted = true;
        const audio = streamAudio;
        void audio.play().catch(() => {
          if (!disposed && streamAudio === audio) {
            playbackFailed = true;
            showToast("语音播放失败，可在文字面板重新播放");
            if (endPending) setTutorState("idle");
          }
        });
      }
    };

    // 返回/断连/新一轮回复：立即停播并释放，避免离开后声音继续
    const teardownTts = () => {
      setAudioPlaying(false);
      if (streamAudio) {
        streamAudio.onended = null;
        streamAudio.onplaying = null;
        streamAudio.onerror = null;
        streamAudio.onpause = streamAudio.onwaiting = null;
        streamAudio.pause();
        streamAudio.src = "";
        streamAudio = null;
      }
      if (streamUrl) {
        URL.revokeObjectURL(streamUrl);
        streamUrl = null;
      }
      sourceBuffer = null;
      mediaSource = null;
      appendQueue.length = 0;
      playStarted = false;
      endPending = false;
      if (fallbackAudio) {
        fallbackAudio.onplaying = null;
        fallbackAudio.onended = null;
        fallbackAudio.onerror = null;
        fallbackAudio.onpause = fallbackAudio.onwaiting = null;
        fallbackAudio.pause();
        fallbackAudio.src = "";
        fallbackAudio = null;
      }
    };

    const ensureStream = () => {
      if (mediaSource || mseDead) return;
      mediaSource = new MediaSource();
      streamUrl = URL.createObjectURL(mediaSource);
      streamAudio = new Audio(streamUrl);
      streamAudio.onplaying = () => {
        if (!disposed) {
          setTutorState("speaking");
          setAudioPlaying(true);
        }
      };
      streamAudio.onpause = streamAudio.onwaiting = () => {
        if (!disposed) setAudioPlaying(false);
      };
      streamAudio.onended = () => {
        if (!disposed) {
          setTutorState("idle");
          setAudioPlaying(false);
        }
      };
      streamAudio.onerror = () => {
        if (!disposed) {
          playbackFailed = true;
          setAudioPlaying(false);
          setTutorState(endPending ? "idle" : "thinking");
          showToast("语音播放失败，可查看文字");
        }
      };
      mediaSource.addEventListener("sourceopen", () => {
        if (!mediaSource || mediaSource.readyState !== "open" || sourceBuffer) return;
        try {
          sourceBuffer = mediaSource.addSourceBuffer("audio/mpeg");
        } catch (err) {
          console.error("addSourceBuffer 失败，回退完整音频播放:", err);
          const finished = endPending;
          teardownTts();
          endPending = finished;
          mseDead = true;
          if (finished) playFallback();
          return;
        }
        sourceBuffer.addEventListener("updateend", () => {
          flushAppendQueue();
          maybeEndStream();
        });
        flushAppendQueue();
      });
    };

    const enqueueChunk = (b64: string) => {
      const bytes = b64ToBytes(b64);
      if (mseSupported && !mseDead) {
        ensureStream();
        appendQueue.push(bytes);
        flushAppendQueue();
      }
    };

    voiceChatClient.connect(
      (msg) => {
        if (disposed) return;
        if (["asr_text", "status", "llm_text", "audio_chunk", "subtitle"].includes(msg.type))
          armResponseTimer();
        else clearResponseTimer();
        switch (msg.type) {
          case "llm_text": {
            // 新一轮回复：停掉上一轮可能还在播的音频，避免新旧声音重叠
            teardownTts();
            stopReplay();
            skipAudio = false;
            playbackFailed = false;
            replyBytes = [];
            completeAudioUrl = null;
            setSubtitles([]);
            const id = ++messageIdRef.current;
            replyId = id;
            setCaptionReplyId(id);
            setDisplayText(msg.data);
            setMessages((items) => [...items, { id, role: "assistant", text: msg.data }]);
            setTutorState("thinking");
            break;
          }
          case "asr_text":
            if (msg.data.trim()) {
              const id = ++messageIdRef.current;
              setMessages((items) => [...items, { id, role: "user", text: msg.data }]);
            }
            break;
          case "subtitle":
            if (replyId !== null) setSubtitles((items) => upsertTimedSentence(items, msg.data));
            break;
          case "audio_chunk":
            replyBytes.push(b64ToBytes(msg.data));
            if (!skipAudio) enqueueChunk(msg.data);
            break;
          case "audio_end": {
            endPending = true;
            if (replyBytes.length && replyId !== null) {
              const audioUrl = URL.createObjectURL(new Blob(replyBytes, { type: "audio/mpeg" }));
              savedAudioUrls.push(audioUrl);
              completeAudioUrl = audioUrl;
              const id = replyId;
              setMessages((items) =>
                items.map((item) => (item.id === id ? { ...item, audioUrl } : item)),
              );
              replyBytes = [];
            }
            if (!mseSupported || mseDead) playFallback();
            else maybeEndStream();
            if (skipAudio || (!streamAudio && !fallbackAudio) || playbackFailed)
              setTutorState("idle");
            break;
          }
          case "no_audio":
            // 后端未识别到有效语音（静音/未收到音频）：弱提醒并复位
            setTutorState("idle");
            useToastStore.getState().showToast(msg.data);
            break;
          case "status":
            break;
          case "error":
            console.error("Voice chat error:", msg.data);
            setTutorState("idle");
            teardownTts();
            useToastStore.getState().showToast(msg.data);
            break;
        }
      },
      (err) => {
        if (disposed) return;
        console.error("Voice chat WebSocket error:", err);
        handleVoiceCancel();
        stopReplay();
        setTutorState("idle");
        setConnected(false);
        teardownTts();
        clearResponseTimer();
        setWsDisconnected(true);
      },
      {
        outlineId: currentKp.outline_id,
        kpId: currentKp.kp_id,
        style: selectedStyle,
      },
      () => {
        if (disposed) return;
        setConnected(true);
        // A short opening question remains on the voice stage; explanations live in the sheet.
        const greeting = dialogueOpening(selectedStyle);
        const greetingId = ++messageIdRef.current;
        setDisplayText(greeting);
        setCaptionReplyId(greetingId);
        setSubtitles([]);
        setMessages([{ id: greetingId, role: "assistant", text: greeting }]);
        setTutorState("idle");
      },
      () => {
        if (disposed) return;
        clearResponseTimer();
        handleVoiceCancel();
        stopReplay();
        teardownTts();
        setConnected(false);
        setTutorState("idle");
        setWsDisconnected(true);
      },
    );

    releasePlaybackRef.current = teardownTts;

    return () => {
      disposed = true;
      clearResponseTimer();
      stopReplay();
      teardownTts();
      releasePlaybackRef.current = () => {};
      playbackTimeRef.current = () => null;
      recordingGenerationRef.current += 1;
      voiceTurnActiveRef.current = false;
      voiceChatClient.disconnect();
      savedAudioUrls.forEach((url) => URL.revokeObjectURL(url));
    };
  }, [
    armResponseTimer,
    clearResponseTimer,
    handleVoiceCancel,
    currentKp,
    started,
    selectedStyle,
    stopReplay,
    showToast,
  ]);

  // Topic changes are preparation-only, including callbacks that arrive after starting.
  const handleSelectKp = useCallback(
    (outlineId: string, outlineDomain: string, kp: KnowledgePoint) => {
      if (startedRef.current) return;
      topicPickedRef.current = true;
      setTopicLoading(false);
      setTopicError(false);
      setCurrentKp({
        outline_id: outlineId,
        outline_domain: outlineDomain,
        kp_id: kp.id,
        kp_title: kp.title,
        kp_description: kp.description,
      });
    },
    [],
  );

  const handleVoiceStart = useCallback(async () => {
    if (voiceTurnActiveRef.current || recordPendingRef.current || !connected) return;
    stopReplay();
    voiceTurnActiveRef.current = true;
    recordPendingRef.current = true;
    const generation = ++recordingGenerationRef.current;
    setCancelArmed(false);
    setRecordStartedAt(null);
    setIsRecording(true);
    try {
      await voiceChatClient.startRecording();
      if (generation !== recordingGenerationRef.current) {
        voiceChatClient.cancelRecording();
        return;
      }
      if (voiceTurnActiveRef.current) setRecordStartedAt(Date.now());
    } catch {
      if (generation === recordingGenerationRef.current) {
        voiceTurnActiveRef.current = false;
        setIsRecording(false);
        setTutorState("idle");
        showToast("录音启动失败，请检查麦克风权限");
      }
    } finally {
      recordPendingRef.current = false;
    }
  }, [connected, stopReplay, showToast]);

  const handleSwipeChange = useCallback((armed: boolean) => setCancelArmed(armed), []);

  const handleVoiceSend = useCallback(async () => {
    if (!voiceTurnActiveRef.current) return;
    voiceTurnActiveRef.current = false;
    setIsRecording(false);
    setCancelArmed(false);
    setTutorState("thinking");
    const generation = recordingGenerationRef.current;
    try {
      await voiceChatClient.ensureReady();
      if (generation !== recordingGenerationRef.current) return;
    } catch {
      voiceChatClient.cancelRecording();
      setTutorState("idle");
      showToast("录音初始化失败，请检查麦克风权限");
      return;
    }
    const hasAudio = voiceChatClient.stopRecording();
    if (!hasAudio) {
      setTutorState("idle");
      showToast("未听清，请按住后再说一次");
      return;
    }
    armResponseTimer();
  }, [armResponseTimer, showToast]);

  const handleVoiceExpire = useCallback(() => {
    if (!voiceTurnActiveRef.current) return;
    if (cancelArmed) {
      handleVoiceCancel();
      return;
    }
    showToast("已录满 60 秒，已发送");
    void handleVoiceSend();
  }, [cancelArmed, handleVoiceCancel, handleVoiceSend, showToast]);

  const stageState = isRecording ? "recording" : tutorState;
  return (
    <div
      className="page scene-chat"
      data-phase={started ? "active" : "setup"}
      data-scene="cafe"
      data-period={period}
      data-guide-busy={isRecording || undefined}
    >
      <div className="flow-environment" aria-hidden="true">
        <img src={DIALOGUE_LIGHTING[period].background} alt="" fetchPriority="high" />
      </div>
      <header className="flow-header">
        <ChatButton
          className="flow-icon-button"
          aria-label={started ? "结束对话" : "返回场景"}
          onClick={() => navigate("/scenes")}
        >
          <UIIcon name="close" />
        </ChatButton>
        <h1>对答如流</h1>
      </header>
      <div className="flow-body">
        <section className="flow-topic" aria-label="当前知识点">
          {started ? (
            <span className="flow-topic-name">{currentKp?.kp_title}</span>
          ) : (
            <ChatButton
              className="flow-topic-pill"
              aria-label="选择知识点"
              onClick={() => setShowKpDropdown(true)}
            >
              <span>
                {currentKp?.kp_title ||
                  (topicLoading ? "正在准备…" : topicError ? "重新选择知识点" : "选择知识点")}
              </span>
              <svg
                width="16"
                height="16"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.8"
                aria-hidden="true"
              >
                <path d="m6 9 6 6 6-6" />
              </svg>
            </ChatButton>
          )}
        </section>
        <section
          className={`flow-stage ${stageState}${cancelArmed ? " canceling" : ""}`}
          aria-label="语音对话"
        >
          <div className="flow-dialogue">
            <div className="flow-speech-bubble">
              <VoiceCaptions
                active={tutorState === "speaking" && !isRecording}
                preparing={tutorState === "thinking"}
                replyKey={captionReplyId}
                sentences={subtitles}
                getTime={getPlaybackTime}
                fallbackText={displayText || dialogueOpening(selectedStyle)}
              />
              <AIGeneratedNotice />
              <svg className="flow-speech-tail" viewBox="0 0 28 22" aria-hidden="true">
                <path d="M0 0H28V19Q28 22 25 20L0 2Z" fill="currentColor" />
              </svg>
            </div>
          </div>
          <div className="flow-voice-art">
            <ConversationMascot
              variant={selectedMascot}
              period={period}
              mood={selectedStyle}
              state={isRecording ? "listening" : tutorState}
              playing={audioPlaying}
              sentences={subtitles}
              getTime={getPlaybackTime}
            />
          </div>
        </section>
      </div>
      {!started && (
        <div className="flow-setup-options" role="group" aria-label="交流风格">
          {DIALOGUE_STYLES.map((style) => (
            <ChatButton
              key={style.id}
              className="flow-personality-option"
              data-style={style.id}
              aria-pressed={selectedStyle === style.id}
              onClick={() => selectStyle(style.id)}
            >
              <UIIcon name={style.icon} width="28" height="28" />
              <span className="flow-personality-copy">
                <strong>{style.name}</strong>
                <span>{style.description}</span>
              </span>
              <span className="flow-personality-radio" aria-hidden="true" />
            </ChatButton>
          ))}
        </div>
      )}
      <footer className="flow-input-deck">
        <div className="flow-transcript-slot">
          {started && (
            <ChatButton
              className="flow-transcript-button"
              disabled={isRecording}
              onClick={() => setShowTranscript(true)}
            >
              <UIIcon name="file" width="18" height="18" />
              查看文字
            </ChatButton>
          )}
        </div>
        <div className="flow-primary-slot">
          {started ? (
            <VoiceButton
              onPressStart={handleVoiceStart}
              onPressSend={handleVoiceSend}
              onPressCancel={handleVoiceCancel}
              onSwipeChange={handleSwipeChange}
              isRecording={isRecording}
              disabled={!connected || tutorState !== "idle" || replayingId !== null}
            />
          ) : (
            <ChatButton
              className="flow-begin-button"
              disabled={!currentKp}
              onClick={() => void beginConversation()}
            >
              开始对话
              <UIIcon name="arrow" width="18" height="18" />
            </ChatButton>
          )}
        </div>
        <p className="flow-input-hint">
          {started && (
            <>
              {isRecording && recordStartedAt !== null && (
                <RecordingStatus
                  startedAt={recordStartedAt}
                  durationMs={MAX_RECORD_MS}
                  onExpire={handleVoiceExpire}
                />
              )}
              {isRecording ? (cancelArmed ? "下滑可继续录音" : "上滑取消") : "松开发送 · 上滑取消"}
            </>
          )}
        </p>
      </footer>

      {showTranscript && (
        <BottomSheet
          title="对话文字"
          onClose={() => {
            stopReplay();
            setShowTranscript(false);
          }}
          className="flow-sheet flow-transcript"
          footer={
            <ChatButton
              className="flow-sheet-dismiss"
              onClick={() => {
                stopReplay();
                setShowTranscript(false);
              }}
            >
              <svg
                width="16"
                height="16"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.8"
                aria-hidden="true"
              >
                <path d="m6 9 6 6 6-6" />
              </svg>
              收起文字，继续对话
            </ChatButton>
          }
        >
          <AIGeneratedNotice className="flow-transcript-note" />
          <div className="flow-messages">
            {messages.map((message) => (
              <article key={message.id} className={`flow-message ${message.role}`}>
                <p className="flow-message-role">{message.role === "user" ? "我" : "学习伙伴"}</p>
                <div className="flow-message-text">
                  {message.text.split(/\n{2,}/).map((paragraph, index) => (
                    <p className="flow-message-paragraph" key={index}>
                      {paragraph}
                    </p>
                  ))}
                </div>
                {message.audioUrl && (
                  <ChatButton
                    className="flow-replay flow-text-button"
                    disabled={tutorState !== "idle"}
                    onClick={() => replayMessage(message)}
                  >
                    <UIIcon name="play" width="15" height="15" />
                    {replayingId === message.id ? "停止播放" : "重新播放"}
                  </ChatButton>
                )}
              </article>
            ))}
          </div>
        </BottomSheet>
      )}

      {!started && showKpDropdown && (
        <KpDropdown
          currentKpId={currentKp?.kp_id ?? null}
          onSelect={handleSelectKp}
          onClose={() => setShowKpDropdown(false)}
        />
      )}
      <AlertDialog
        open={wsDisconnected}
        title="连接已断开"
        description="本次对话已结束，请返回后重新进入。"
        confirmText="返回场景"
        onConfirm={() => navigate("/scenes")}
      />
    </div>
  );
};

export default SceneChat;
