import { useEffect, useRef, useState } from "react";

/** A timer beside the recording controls; the companion conveys conversation state. */
export default function RecordingStatus({
  startedAt,
  durationMs,
  onExpire,
}: {
  startedAt: number;
  durationMs: number;
  onExpire: () => void;
}) {
  const [elapsed, setElapsed] = useState(0);
  const expire = useRef(onExpire);
  useEffect(() => {
    expire.current = onExpire;
  }, [onExpire]);
  useEffect(() => {
    const update = () => {
      const elapsedMs = Math.max(0, Date.now() - startedAt);
      setElapsed(Math.floor(elapsedMs / 1000));
      if (elapsedMs >= durationMs) {
        window.clearInterval(timer);
        expire.current();
      }
    };
    const timer = window.setInterval(update, 100);
    update();
    return () => window.clearInterval(timer);
  }, [startedAt, durationMs]);
  const remaining = Math.max(0, Math.ceil(durationMs / 1000) - elapsed);
  return (
    <span aria-live="off" className={`flow-record-time${remaining <= 3 ? " ending" : ""}`}>
      {remaining <= 10
        ? `剩余 ${remaining} 秒`
        : `${String(Math.floor(elapsed / 60)).padStart(2, "0")}:${String(elapsed % 60).padStart(2, "0")}`}
    </span>
  );
}
