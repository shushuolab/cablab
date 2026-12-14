import { useCallback, useEffect, useRef, useState } from "react";
import type { DebateScoreEvent, DebateSession } from "@/services/debate";
import { SETTLE_MS } from "./scoreGeometry";

export interface ScorePlayback {
  event: DebateScoreEvent;
  phase: "flight" | "impact";
  startedAt: number;
}

/** 评分轮询与视觉时间线分离：碰盘才加球、改变倾角；历史恢复不重播。 */
export default function useScorePlayback(session: DebateSession | null) {
  const [shown, setShown] = useState<DebateScoreEvent[] | null>(null);
  const [active, setActive] = useState<ScorePlayback | null>(null);
  const seen = useRef(new Set<string>());
  const queue = useRef<DebateScoreEvent[]>([]);
  const initialized = useRef(false);
  const playing = useRef(false);
  const alive = useRef(true);
  const timers = useRef(new Set<ReturnType<typeof setTimeout>>());
  const snapshot = useRef<DebateScoreEvent[]>([]);
  const current = useRef<ScorePlayback | null>(null);
  const phaseDone = useRef<(id: string, phase: ScorePlayback["phase"]) => void>(() => {});
  const presented = useRef<DebateScoreEvent[]>([]);
  const schedule = useCallback((action: () => void, delay: number) => {
    const timer = setTimeout(() => {
      timers.current.delete(timer);
      if (alive.current) action();
    }, delay);
    timers.current.add(timer);
  }, []);
  const finishAll = useCallback(() => {
    for (const timer of timers.current) clearTimeout(timer);
    timers.current.clear();
    queue.current = [];
    playing.current = false;
    current.current = null;
    presented.current = [...snapshot.current];
    setShown(presented.current);
    setActive(null);
  }, []);
  const pump = useCallback(
    function playNext() {
      if (playing.current || !alive.current) return;
      const event = queue.current.shift();
      if (!event) return;
      playing.current = true;
      const score: ScorePlayback = { event, phase: "flight", startedAt: performance.now() };
      current.current = score;
      setActive(score);
      if (!event.points) schedule(() => phaseDone.current(event.id, "flight"), 200);
    },
    [schedule],
  );
  const completePhase = useCallback(
    (id: string, phase: ScorePlayback["phase"]) => {
      const score = current.current;
      if (!alive.current || !score || score.event.id !== id || score.phase !== phase) return;
      if (phase === "flight") {
        presented.current = [...presented.current, score.event];
        setShown(presented.current);
        const impact: ScorePlayback = {
          event: score.event,
          phase: "impact",
          startedAt: performance.now(),
        };
        current.current = impact;
        setActive(impact);
        if (!score.event.points) schedule(() => phaseDone.current(id, "impact"), SETTLE_MS);
      } else {
        current.current = null;
        playing.current = false;
        setActive(null);
        schedule(pump, 0);
      }
    },
    [schedule, pump],
  );
  useEffect(() => {
    phaseDone.current = completePhase;
  }, [completePhase]);
  useEffect(() => {
    alive.current = true;
    const visibility = () => {
      if (document.hidden) finishAll();
    };
    const motion = window.matchMedia("(prefers-reduced-motion: reduce)");
    const reduce = () => {
      if (motion.matches) finishAll();
    };
    motion.addEventListener("change", reduce);
    document.addEventListener("visibilitychange", visibility);
    const pending = timers.current;
    return () => {
      alive.current = false;
      for (const timer of pending) clearTimeout(timer);
      pending.clear();
      document.removeEventListener("visibilitychange", visibility);
      motion.removeEventListener("change", reduce);
    };
  }, [finishAll]);
  useEffect(() => {
    if (!session) return;
    const events = session.score_events ?? [];
    snapshot.current = events;
    if (!initialized.current) {
      initialized.current = true;
      seen.current = new Set(events.map((event) => event.id));
      presented.current = events;
      schedule(() => setShown(presented.current), 0);
      return;
    }
    for (const event of events) {
      if (!seen.current.has(event.id)) {
        seen.current.add(event.id);
        queue.current.push(event);
      }
    }
    if (document.hidden || window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      schedule(finishAll, 0);
    } else schedule(pump, 0);
  }, [session, schedule, pump, finishAll]);
  return {
    events: shown ?? session?.score_events ?? [],
    active,
    completePhase,
    busy:
      active !== null || (shown !== null && (session?.score_events?.length ?? 0) > shown.length),
  };
}
