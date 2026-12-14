import { type FC, type MouseEvent, useEffect, useRef, useState } from "react";

interface HomeCarouselDotsProps {
  itemCount: number;
  progress: number;
  activeIndex: number;
  onDotClick: (index: number) => void;
}

interface DotState {
  scale: number;
  opacity: number;
  activeWeight: number;
}

const CENTER_SPACING = 14;

const STATES = {
  A: { scale: 1, opacity: 1, activeWeight: 1 },
  B: { scale: 1, opacity: 0.4, activeWeight: 0 },
  C: { scale: 0.75, opacity: 0.3, activeWeight: 0 },
  D: { scale: 0.5, opacity: 0.15, activeWeight: 0 },
  E: { scale: 0, opacity: 0, activeWeight: 0 },
} as const;

// Predefined visual patterns for each active-slot position in the 5-slot window.
const STATE_ARRAYS: DotState[][] = [
  [STATES.A, STATES.B, STATES.C, STATES.D, STATES.E], // active at left edge (slot 0)
  [STATES.B, STATES.A, STATES.B, STATES.C, STATES.D], // active at slot 1
  [STATES.D, STATES.C, STATES.A, STATES.C, STATES.D], // active centered (slot 2)
  [STATES.D, STATES.C, STATES.B, STATES.A, STATES.B], // active at slot 3
  [STATES.E, STATES.D, STATES.C, STATES.B, STATES.A], // active at right edge (slot 4)
];

const clamp = (value: number, min: number, max: number) => Math.max(min, Math.min(max, value));

const lerp = (a: number, b: number, t: number) => a + (b - a) * t;

const interpolateState = (a: DotState, b: DotState, t: number): DotState => ({
  scale: lerp(a.scale, b.scale, t),
  opacity: lerp(a.opacity, b.opacity, t),
  activeWeight: lerp(a.activeWeight, b.activeWeight, t),
});

const sampleArray = (arr: DotState[], index: number): DotState => {
  const lower = Math.floor(index);
  const upper = Math.ceil(index);
  if (lower < 0 || upper >= arr.length) return STATES.E;
  if (lower === upper) return arr[lower]!;
  return interpolateState(arr[lower]!, arr[upper]!, index - lower);
};

const getBlendedArray = (activeSlot: number): DotState[] => {
  const lower = Math.floor(activeSlot);
  const upper = Math.ceil(activeSlot);
  const lowerArray = STATE_ARRAYS[lower]!;
  if (lower === upper) return lowerArray;
  const upperArray = STATE_ARRAYS[upper]!;
  const t = activeSlot - lower;
  return lowerArray.map((state, idx) => interpolateState(state, upperArray[idx]!, t));
};

const HomeCarouselDots: FC<HomeCarouselDotsProps> = ({
  itemCount,
  progress,
  activeIndex,
  onDotClick,
}) => {
  const trackRef = useRef<HTMLDivElement>(null);
  const [prefersReducedMotion] = useState(
    () =>
      typeof window !== "undefined" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches,
  );

  // Touch-drag: press and slide on the dot strip to scrub through cards.
  useEffect(() => {
    const track = trackRef.current;
    if (!track) return;

    const handlePointerDown = (downEvt: PointerEvent) => {
      const startX = downEvt.clientX;
      const container = track.closest(".home-carousel") as HTMLElement | null;
      if (!container) return;
      const startScroll = container.scrollLeft;
      let moved = false;

      track.setPointerCapture(downEvt.pointerId);

      const handleMove = (moveEvt: PointerEvent) => {
        const dx = moveEvt.clientX - startX;
        if (Math.abs(dx) > 2) moved = true;
        const maxScroll = container.scrollWidth - container.clientWidth;
        if (maxScroll <= 0) return;
        const target = clamp(startScroll - dx, 0, maxScroll);
        container.scrollTo({ left: target, behavior: "instant" });
      };

      const handleUp = (upEvt: PointerEvent) => {
        track.removeEventListener("pointermove", handleMove);
        track.removeEventListener("pointerup", handleUp);
        track.removeEventListener("pointercancel", handleUp);
        try {
          track.releasePointerCapture(upEvt.pointerId);
        } catch {
          // already released
        }
        if (moved) {
          const maxScroll = container.scrollWidth - container.clientWidth;
          const idx =
            maxScroll > 0 ? Math.round((container.scrollLeft / maxScroll) * (itemCount - 1)) : 0;
          onDotClick(clamp(idx, 0, itemCount - 1));
        }
      };

      track.addEventListener("pointermove", handleMove);
      track.addEventListener("pointerup", handleUp);
      track.addEventListener("pointercancel", handleUp);
    };

    track.addEventListener("pointerdown", handlePointerDown);
    return () => {
      track.removeEventListener("pointerdown", handlePointerDown);
    };
  }, [itemCount, onDotClick]);

  if (itemCount <= 1) return null;

  const smoothProgress = prefersReducedMotion ? Math.round(progress) : progress;

  // Simple equal-sized dots for 2–5 items.
  if (itemCount <= 5) {
    return (
      <div
        className="home-carousel-dots home-carousel-dots--simple"
        role="tablist"
        aria-label="目标分页"
      >
        {Array.from({ length: itemCount }).map((_, index) => {
          const isActive = index === activeIndex;
          return (
            <button
              key={index}
              type="button"
              className="home-carousel-dot-hit"
              role="tab"
              aria-label={`切换到第 ${index + 1} 个目标`}
              aria-current={isActive ? "true" : undefined}
              aria-selected={isActive}
              onClick={() => onDotClick(index)}
            >
              <span className="home-carousel-dot-visual" style={{ transform: "scale(1)" }}>
                <span
                  className="home-carousel-dot-bg"
                  style={{ opacity: isActive ? 1 : STATES.B.opacity }}
                />
                <span className="home-carousel-dot-active" style={{ opacity: isActive ? 1 : 0 }} />
              </span>
            </button>
          );
        })}
      </div>
    );
  }

  // Dynamic scaling dots for 6+ items.
  const clampedProgress = clamp(smoothProgress, 0, itemCount - 1);
  const windowOffset = clamp(clampedProgress - 2, 0, itemCount - 5);
  const activeSlot = clamp(clampedProgress - windowOffset, 0, 4);
  const blendedArray = getBlendedArray(activeSlot);

  // Pad with hidden states so dots entering/leaving the window fade smoothly.
  const paddedArray = [STATES.E, ...blendedArray, STATES.E];

  const overshoot = smoothProgress - clampedProgress;
  const damping =
    overshoot === 0 ? 0 : -Math.sign(overshoot) * Math.min(Math.abs(overshoot) * 6, 12);

  const handleTrackClick = (e: MouseEvent<HTMLDivElement>) => {
    const track = trackRef.current;
    if (!track) return;
    const rect = track.getBoundingClientRect();
    const centerX = rect.left + rect.width / 2;
    const clickX = e.clientX - centerX - damping;
    const slot = Math.round(clickX / CENTER_SPACING + 2);
    const index = slot + windowOffset;
    onDotClick(clamp(index, 0, itemCount - 1));
  };

  return (
    <div
      className="home-carousel-dots home-carousel-dots--dynamic"
      role="tablist"
      aria-label="目标分页"
    >
      <div
        ref={trackRef}
        className="home-carousel-dots-track"
        style={{ transform: `translateX(${damping}px)` }}
        onClick={handleTrackClick}
      >
        {Array.from({ length: itemCount }).map((_, index) => {
          const slot = index - windowOffset;
          const state = sampleArray(paddedArray, slot + 1);
          const visible = state.opacity > 0.01 && state.scale > 0.01;
          const x = (slot - 2) * CENTER_SPACING;
          const isActive = index === activeIndex;

          return (
            <button
              key={index}
              type="button"
              className="home-carousel-dot-hit"
              role="tab"
              aria-label={`切换到第 ${index + 1} 个目标`}
              aria-current={isActive ? "true" : undefined}
              aria-selected={isActive}
              tabIndex={visible ? 0 : -1}
              aria-hidden={!visible}
              onClick={() => onDotClick(index)}
              style={{
                left: `calc(50% + ${x}px)`,
                pointerEvents: "none",
              }}
            >
              <span
                className="home-carousel-dot-visual"
                style={{ transform: `scale(${state.scale})` }}
              >
                <span className="home-carousel-dot-bg" style={{ opacity: state.opacity }} />
                <span
                  className="home-carousel-dot-active"
                  style={{ opacity: state.activeWeight }}
                />
              </span>
            </button>
          );
        })}
      </div>
    </div>
  );
};

export default HomeCarouselDots;
