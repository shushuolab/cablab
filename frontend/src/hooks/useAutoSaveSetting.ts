import { useEffect, useRef, useState } from "react";
import { readGoalMemory, writeGoalMemory } from "@/utils/goalConversationMemory";

/** Keep the latest edit while an earlier request is pending, and flush on leaving the editor. */
export function useAutoSaveSetting<T>({
  value: serverValue,
  onSave,
  validate,
  storageKey,
}: {
  value: T;
  onSave: (value: T) => Promise<void>;
  validate: (value: T) => string | null;
  storageKey?: string;
}) {
  const [initial] = useState(() =>
    storageKey ? readGoalMemory<T | null>(storageKey, null) : null,
  );
  const [value, setValue] = useState<T>(initial ?? serverValue);
  const restoring = initial !== null && JSON.stringify(initial) !== JSON.stringify(serverValue);
  const [dirty, setDirty] = useState(restoring);
  const [synced, setSynced] = useState(serverValue);
  const [status, setStatus] = useState<"idle" | "saving" | "error">(restoring ? "error" : "idle");
  const [error, setError] = useState(
    restoring && initial !== null ? (validate(initial) ?? "未更新") : "",
  );
  if (serverValue !== synced) {
    setSynced(serverValue);
    if (!dirty) setValue(serverValue);
  }
  useEffect(() => {
    if (storageKey && initial !== null && JSON.stringify(initial) === JSON.stringify(serverValue))
      writeGoalMemory(storageKey, null);
  }, [initial, serverValue, storageKey]);
  const current = useRef(value);
  const saved = useRef(JSON.stringify(serverValue));
  const previousServer = useRef(serverValue);
  const mounted = useRef(true);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const running = useRef<Promise<boolean> | null>(null);
  const callbacks = useRef({ onSave, validate });
  useEffect(() => {
    callbacks.current = { onSave, validate };
  }, [onSave, validate]);
  useEffect(() => {
    current.current = value;
    if (serverValue !== previousServer.current) {
      previousServer.current = serverValue;
      if (!dirty) saved.current = JSON.stringify(serverValue);
    }
  }, [value, dirty, serverValue]);

  function cancelTimer() {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
  }
  function flush(): Promise<boolean> {
    cancelTimer();
    if (running.current) return running.current.then((ok) => (ok ? flush() : false));
    const next = current.current;
    const invalid = callbacks.current.validate(next);
    if (invalid) {
      if (mounted.current) {
        setError(invalid);
        setStatus("error");
      }
      return Promise.resolve(false);
    }
    const key = JSON.stringify(next);
    if (key === saved.current) {
      if (mounted.current) {
        setDirty(false);
        setError("");
        setStatus("idle");
      }
      if (storageKey) writeGoalMemory(storageKey, null);
      return Promise.resolve(true);
    }
    if (mounted.current) {
      setStatus("saving");
      setError("");
    }
    const request = (async () => {
      try {
        await callbacks.current.onSave(next);
        saved.current = key;
        if (JSON.stringify(current.current) === key) {
          if (mounted.current) {
            setDirty(false);
            setStatus("idle");
          }
          if (storageKey) writeGoalMemory(storageKey, null);
        }
        return true;
      } catch (e) {
        if (mounted.current) {
          setStatus("error");
          setError(e instanceof Error ? e.message : "未更新，轻点重试");
        }
        return false;
      } finally {
        running.current = null;
      }
    })();
    running.current = request;
    return request.then((ok) =>
      ok && JSON.stringify(current.current) !== saved.current ? flush() : ok,
    );
  }
  const flushRef = useRef(flush);
  useEffect(() => {
    flushRef.current = flush;
  });
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      if (timer.current) {
        cancelTimer();
        void flushRef.current();
      }
    };
  }, []);
  function change(next: T, delay = 600) {
    current.current = next;
    setValue(next);
    setDirty(true);
    setError("");
    setStatus(running.current ? "saving" : "idle");
    if (storageKey) writeGoalMemory(storageKey, next);
    cancelTimer();
    if (!callbacks.current.validate(next)) {
      if (delay === 0) void flush();
      else
        timer.current = setTimeout(() => {
          timer.current = null;
          void flushRef.current();
        }, delay);
    }
  }
  return { value, change, flush, pause: cancelTimer, status, error, dirty };
}
