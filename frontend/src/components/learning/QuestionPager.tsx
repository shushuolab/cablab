import { useLayoutEffect, useRef, useState } from "react";
import type { ReactNode, PointerEvent } from "react";

export interface QuestionSwipeHandle {
  /** A local card action consumes the swipe; null lets the pager navigate. */
  getSwipeHandler: (direction: -1 | 1) => (() => void) | null;
}

interface Props {
  cardKey: string;
  previousKey: string;
  nextKey: string;
  children: ReactNode;
  previous: ReactNode;
  next: ReactNode;
  canPrevious: boolean;
  canNext: boolean;
  disabled: boolean;
  getSwipeHandler: QuestionSwipeHandle["getSwipeHandler"];
  onNavigate: (direction: -1 | 1) => Promise<void>;
}

/** Horizontal paging, following Android ViewPager's drag / settle model.
 * Vertical pan stays native; a cancelled or short drag snaps back to its card.
 */
export default function QuestionPager({
  cardKey,
  previousKey,
  nextKey,
  children,
  previous,
  next,
  canPrevious,
  canNext,
  disabled,
  getSwipeHandler,
  onNavigate,
}: Props) {
  const viewport = useRef<HTMLDivElement>(null);
  const track = useRef<HTMLDivElement>(null);
  const gesture = useRef<{
    id: number;
    x: number;
    y: number;
    at: number;
    dx: number;
    axis: "x" | "y" | null;
    previousHandler: (() => void) | null;
    nextHandler: (() => void) | null;
  } | null>(null);
  const latestCardKey = useRef(cardKey);
  const suppressClick = useRef(false);
  const busy = useRef(false);
  const [settling, setSettling] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useLayoutEffect(() => {
    latestCardKey.current = cardKey;
    if (track.current) {
      track.current.style.transition = "none";
      track.current.style.transform = "none";
    }
    gesture.current = null;
    busy.current = false;
    if (timer.current) clearTimeout(timer.current);
    return () => {
      if (timer.current) clearTimeout(timer.current);
    };
  }, [cardKey]);

  const move = (dx: number, animate = false) => {
    if (!track.current) return;
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    track.current.style.transition =
      animate && !reduced ? "transform 220ms cubic-bezier(.2,.8,.2,1)" : "none";
    track.current.style.transform = dx ? `translateX(${dx}px)` : "none";
  };

  const cancel = () => {
    gesture.current = null;
    move(0, true);
  };

  const finish = (event: PointerEvent<HTMLDivElement>) => {
    const g = gesture.current;
    gesture.current = null;
    if (!g || g.id !== event.pointerId || g.axis !== "x") return;
    const width = viewport.current?.clientWidth ?? 1;
    const direction = g.dx < 0 ? 1 : -1;
    const distance = Math.abs(g.dx);
    const velocity = distance / Math.max(1, performance.now() - g.at);
    const handler = direction === 1 ? g.nextHandler : g.previousHandler;
    const allowed = !!handler || (direction === 1 ? canNext : canPrevious);
    if (!allowed || disabled || (distance < width * 0.23 && !(distance > 32 && velocity > 0.45))) {
      move(0, true);
      return;
    }
    if (handler) {
      move(0);
      handler();
      return;
    }
    busy.current = true;
    setSettling(true);
    move(-direction * width, true);
    timer.current = setTimeout(
      () => {
        void onNavigate(direction).finally(() => {
          // A failed request or an end-of-session dialog keeps the same card.
          // React commits the cached destination before the next paint. Do not
          // reset the outgoing slide in the promise microtask (it flashes the old card).
          requestAnimationFrame(() => {
            if (latestCardKey.current === cardKey) move(0);
            busy.current = false;
            setSettling(false);
          });
        });
      },
      window.matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 220,
    );
  };

  return (
    <div
      ref={viewport}
      className="question-pager"
      aria-busy={disabled || settling}
      onPointerDownCapture={(e) => {
        suppressClick.current = false;
        if (disabled || busy.current) return;
        if (!e.isPrimary || e.button !== 0) {
          cancel();
          return;
        }
        const target = e.target as HTMLElement;
        if (
          target.closest(
            "input, textarea, [contenteditable=true], [role=slider], [data-swipe-ignore]",
          )
        )
          return;
        // Leave the system's screen-edge back gesture to Android.
        if (e.clientX < 24 || e.clientX > window.innerWidth - 24) return;
        gesture.current = {
          id: e.pointerId,
          x: e.clientX,
          y: e.clientY,
          at: performance.now(),
          dx: 0,
          axis: null,
          // Keep the intent from touch-down even if a flip settles before release.
          previousHandler: getSwipeHandler(-1),
          nextHandler: getSwipeHandler(1),
        };
      }}
      onPointerMove={(e) => {
        const g = gesture.current;
        if (!g || g.id !== e.pointerId || busy.current) return;
        const dx = e.clientX - g.x;
        const dy = e.clientY - g.y;
        if (!g.axis && Math.max(Math.abs(dx), Math.abs(dy)) > 10) {
          g.axis = Math.abs(dx) > Math.abs(dy) * 1.25 ? "x" : "y";
          if (g.axis === "x") {
            suppressClick.current = true;
            e.currentTarget.setPointerCapture(e.pointerId);
          }
        }
        if (g.axis !== "x") return;
        e.preventDefault();
        g.dx = dx;
        // Flipping back or closing a result sheet keeps the current page in place.
        if (dx < 0 ? g.nextHandler : g.previousHandler) {
          move(0);
          return;
        }
        const allowed = dx < 0 ? canNext : canPrevious;
        move(allowed ? dx : dx * 0.18);
      }}
      onPointerUp={finish}
      onPointerCancel={cancel}
      onLostPointerCapture={(e) => {
        // Taking capture from a pressed child also bubbles its lost-capture event.
        if (e.target === e.currentTarget && gesture.current) cancel();
      }}
      onClickCapture={(e) => {
        if ((suppressClick.current && e.detail !== 0) || busy.current) {
          e.preventDefault();
          e.stopPropagation();
        }
      }}
    >
      <div ref={track} className="question-pager-track">
        <div
          key={previousKey}
          className="question-pager-page pager-preview"
          inert
          aria-hidden="true"
        >
          {previous}
        </div>
        <div key={cardKey} className="question-pager-page" inert={settling || undefined}>
          {children}
        </div>
        <div key={nextKey} className="question-pager-page pager-preview" inert aria-hidden="true">
          {next}
        </div>
      </div>
    </div>
  );
}
