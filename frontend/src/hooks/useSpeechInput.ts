import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { SpeechInputSession } from "@/services/speechInput";
import { haptics } from "@/utils/haptics";

export type SpeechPhase = "idle" | "preparing" | "recording" | "transcribing" | "error";

export function useSpeechInput(options: {
  disabled: boolean;
  contextKey?: string;
  onResult: (text: string) => void;
  onRecover: (text: string) => void;
}) {
  const latest = useRef(options);
  useLayoutEffect(() => {
    latest.current = options;
  });
  const active = useRef<SpeechInputSession | null>(null);
  const activeContext = useRef(options.contextKey);
  const phaseRef = useRef<SpeechPhase>("idle");
  const final = useRef<Promise<string> | null>(null);
  const limitTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const [phase, setPhase] = useState<SpeechPhase>("idle");
  const [error, setError] = useState("");
  const [limited, setLimited] = useState(false);

  function transition(next: SpeechPhase) {
    phaseRef.current = next;
    setPhase(next);
  }
  function cancel() {
    const session = active.current;
    active.current = null;
    clearTimeout(limitTimer.current);
    final.current = null;
    session?.cancel();
    transition("idle");
    setLimited(false);
  }
  function current(session: SpeechInputSession) {
    return (
      active.current === session &&
      !latest.current.disabled &&
      activeContext.current === latest.current.contextKey
    );
  }
  function failed(session: SpeechInputSession, failure: Error) {
    if (!current(session)) return;
    active.current = null;
    clearTimeout(limitTimer.current);
    final.current = null;
    session.cancel();
    if (session.latestText) latest.current.onRecover(session.latestText);
    setError(session.latestText ? "识别中断，已保留文字，可编辑后发送" : failure.message);
    transition("error");
    setLimited(false);
  }

  async function start() {
    if (active.current || latest.current.disabled || document.hidden) return;
    const session = new SpeechInputSession((failure) => failed(session, failure));
    active.current = session;
    activeContext.current = latest.current.contextKey;
    final.current = null;
    setError("");
    setLimited(false);
    transition("preparing");
    try {
      await session.start();
      if (!current(session)) return;
      transition("recording");
      haptics.light();
      limitTimer.current = setTimeout(() => {
        if (!current(session)) return;
        // Stop capture at one minute; returning text still requires a release.
        final.current = session.finish();
        void final.current.catch(() => {});
        setLimited(true);
      }, 60000);
    } catch (failure) {
      failed(session, failure instanceof Error ? failure : new Error("录音启动失败，请重试"));
    }
  }

  async function finish() {
    const session = active.current;
    if (!session) return;
    if (phaseRef.current === "preparing") {
      cancel();
      return;
    }
    if (phaseRef.current !== "recording") return;
    transition("transcribing");
    clearTimeout(limitTimer.current);
    try {
      const text = await (final.current ?? session.finish());
      if (!current(session)) return;
      active.current = null;
      final.current = null;
      setLimited(false);
      if (!text) {
        setError("未识别到语音，请重试");
        transition("error");
      } else {
        transition("idle");
        latest.current.onResult(text);
      }
    } catch (failure) {
      failed(session, failure instanceof Error ? failure : new Error("语音识别失败，请重试"));
    }
  }

  useEffect(() => {
    const abort = () => {
      const session = active.current;
      active.current = null;
      clearTimeout(limitTimer.current);
      final.current = null;
      session?.cancel();
    };
    const stop = () => {
      abort();
      transition("idle");
      setLimited(false);
    };
    const hidden = () => {
      if (document.hidden) stop();
    };
    document.addEventListener("visibilitychange", hidden);
    window.addEventListener("pagehide", stop);
    window.addEventListener("blur", stop);
    return () => {
      abort();
      document.removeEventListener("visibilitychange", hidden);
      window.removeEventListener("pagehide", stop);
      window.removeEventListener("blur", stop);
    };
  }, []);

  // Invalidate the session before any late promise can reach a changed recipient.
  useLayoutEffect(() => {
    if (options.disabled || activeContext.current !== options.contextKey) {
      const session = active.current;
      active.current = null;
      clearTimeout(limitTimer.current);
      final.current = null;
      session?.cancel();
      phaseRef.current = "idle";
      const reset = setTimeout(() => {
        if (!active.current) {
          setPhase("idle");
          setLimited(false);
        }
      }, 0);
      return () => clearTimeout(reset);
    }
  }, [options.disabled, options.contextKey]);

  return { phase, error, limited, start, finish, cancel };
}
