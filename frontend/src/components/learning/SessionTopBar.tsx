import { useEffect, useRef, useState } from "react";
import type { FC } from "react";
import { useSessionStore } from "@/stores/session";

interface Props {
  /** 1-based index of the question currently on screen */
  current: number;
  total: number;
  /** consecutive-correct count within this session (streak) */
  streak: number;
  onExit: () => void;
}

/** Every slot stays visible; color describes the answer, the outline marks browsing position. */
const ProgressPips: FC<{ current: number; total: number }> = ({ current, total }) => {
  const cards = useSessionStore((s) => s.cards);
  const grades = new Map(cards.map((card) => [card.index, card.grading]));
  const completed = cards.filter((card) => card.grading).length;
  const correct = cards.filter((card) => card.grading?.is_correct).length;
  return (
    <div
      className="progress-pips"
      role="progressbar"
      aria-valuemin={0}
      aria-valuemax={total}
      aria-valuenow={completed}
      aria-valuetext={`答对 ${correct} 题，答错 ${completed - correct} 题，未答 ${Math.max(0, total - completed)} 题`}
      aria-label={`第 ${current} 题，共 ${total} 题，已答 ${completed} 题`}
      style={{ gap: `${Math.min(4, 40 / Math.max(total, 1))}px` }}
    >
      {Array.from({ length: total }, (_, i) => {
        const grade = grades.get(i);
        const status = grade ? (grade.is_correct ? "correct" : "incorrect") : "unanswered";
        return <span key={i} className={`pip ${status}${i === current - 1 ? " current" : ""}`} />;
      })}
    </div>
  );
};

/**
 * Streak flame: lights up at 2+ consecutive correct answers, spring-enters on
 * first appearance and pops on every increment. Turns "hot" (stronger glow)
 * at 5+. Purely decorative — aria-hidden, the count is announced via the pip
 * progressbar label instead.
 */
const StreakFlame: FC<{ streak: number }> = ({ streak }) => {
  const [bump, setBump] = useState(false);
  const prevRef = useRef(streak);

  useEffect(() => {
    if (streak > prevRef.current && streak >= 2) {
      setBump(true);
      const t = setTimeout(() => setBump(false), 500);
      prevRef.current = streak;
      return () => clearTimeout(t);
    }
    prevRef.current = streak;
  }, [streak]);

  if (streak < 2) return null;

  return (
    <span
      className={`streak-flame${streak >= 5 ? " hot" : ""}${bump ? " bump" : ""}`}
      aria-hidden="true"
    >
      <svg
        viewBox="0 0 24 24"
        width="15"
        height="15"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
      >
        <path d="M8.5 14.5A2.5 2.5 0 0 0 11 12c0-1.38-.5-2-1-3-1.072-2.143-.224-4.054 2-6 .5 2.5 2 4.9 4 6.5 2 1.6 3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.153.433-2.294 1-3a2.5 2.5 0 0 0 2.5 2.5z" />
      </svg>
      <span className="streak-count">{streak}</span>
    </span>
  );
};

/**
 * Round ✕ button that leaves the session. Exported for the pre-question
 * screens (overview / loading error) which render no pip row.
 */
export const SessionExitButton: FC<{ onClick: () => void }> = ({ onClick }) => (
  <button type="button" className="btn-exit-session" onClick={onClick} aria-label="退出练习">
    <svg
      viewBox="0 0 24 24"
      width="16"
      height="16"
      fill="none"
      stroke="currentColor"
      strokeWidth="2.4"
      strokeLinecap="round"
      aria-hidden="true"
    >
      <line x1="18" y1="6" x2="6" y2="18" />
      <line x1="6" y1="6" x2="18" y2="18" />
    </svg>
  </button>
);

/**
 * Session top bar: exit affordance + segmented progress + streak + counter.
 * Shared by the answering, grading, result and skeleton-loading phases so the
 * header never jumps between states (same structure, same heights).
 *
 * Progress is always question-based (pips / x-of-N), matching mainstream
 * learning apps: within a session the unit of work is the question, and
 * per-question time is unpredictable, so a time bar here would jump erratically
 * and read as "minutes completed" rather than the budget it actually is. The
 * daily time budget lives on the home dashboard (今日学习 x/y 分) instead.
 *
 * The ✕ exits without confirmation on purpose: an in-progress session is
 * resumable server-side (掌握页「今日之约」/ 继续清欠 pick it back up), so
 * leaving is non-destructive and a confirm dialog would only add friction.
 */
const SessionTopBar: FC<Props> = ({ current, total, streak, onExit }) => {
  return (
    <div className="session-top-row">
      <SessionExitButton onClick={onExit} />
      <ProgressPips current={current} total={total} />
      <StreakFlame streak={streak} />
      <span className="progress-count" aria-hidden="true">
        {current}/{total}
      </span>
    </div>
  );
};

export default SessionTopBar;
