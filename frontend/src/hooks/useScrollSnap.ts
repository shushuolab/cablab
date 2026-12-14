import { useCallback, useEffect, useRef, useState } from "react";

interface UseScrollSnapOptions {
  itemCount: number;
  initialIndex?: number;
}

interface UseScrollSnapReturn {
  containerRef: React.RefObject<HTMLDivElement | null>;
  activeIndex: number;
  progress: number;
  scrollToIndex: (index: number) => void;
}

export function useScrollSnap({
  itemCount,
  initialIndex = 0,
}: UseScrollSnapOptions): UseScrollSnapReturn {
  const containerRef = useRef<HTMLDivElement>(null);
  const [activeIndex, setActiveIndex] = useState(
    Math.max(0, Math.min(itemCount - 1, initialIndex)),
  );
  const [progress, setProgress] = useState(Math.max(0, Math.min(itemCount - 1, initialIndex)));
  const rafRef = useRef<number | null>(null);

  const scrollToIndex = useCallback(
    (index: number) => {
      const container = containerRef.current;
      if (!container || itemCount === 0) return;
      const clamped = Math.max(0, Math.min(itemCount - 1, index));
      const child = container.children[clamped] as HTMLElement | undefined;
      child?.scrollIntoView({ behavior: "smooth", inline: "center", block: "nearest" });
    },
    [itemCount],
  );

  useEffect(() => {
    const container = containerRef.current;
    if (!container || itemCount === 0) return undefined;

    const updateProgress = () => {
      const maxScroll = container.scrollWidth - container.clientWidth;
      if (maxScroll <= 0) {
        setProgress(0);
        setActiveIndex(0);
        return;
      }
      const nextProgress = (container.scrollLeft / maxScroll) * (itemCount - 1);
      setProgress(nextProgress);
      setActiveIndex(Math.round(nextProgress));
    };

    const handleScroll = () => {
      if (rafRef.current !== null) return;
      rafRef.current = requestAnimationFrame(() => {
        rafRef.current = null;
        updateProgress();
      });
    };

    updateProgress();
    container.addEventListener("scroll", handleScroll, { passive: true });
    return () => {
      container.removeEventListener("scroll", handleScroll);
      if (rafRef.current !== null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
    };
  }, [itemCount]);

  return { containerRef, activeIndex, progress, scrollToIndex };
}
