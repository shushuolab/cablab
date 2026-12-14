import { useEffect, useRef } from "react";

interface SwipeCallbacks {
  onSwipeLeft?: () => void;
  onSwipeRight?: () => void;
  onSwipeDown?: () => void;
  onSwipeUp?: () => void;
}

interface SwipeOptions {
  threshold?: number;
}

function getTouchXY(touchList: TouchList): [number, number] {
  const t = touchList[0];
  return t ? [t.clientX, t.clientY] : [0, 0];
}

// Swipes starting inside a text input are cursor/selection gestures, not navigation
function isTextInput(el: EventTarget | null): boolean {
  if (!(el instanceof HTMLElement)) return false;
  const tag = el.tagName;
  return tag === "TEXTAREA" || tag === "INPUT" || el.isContentEditable;
}

export function useSwipe(callbacks: SwipeCallbacks, options: SwipeOptions = {}) {
  const threshold = options.threshold ?? 50;
  const callbacksRef = useRef(callbacks);
  const startXRef = useRef(0);
  const startYRef = useRef(0);
  const skipRef = useRef(false);

  useEffect(() => {
    callbacksRef.current = callbacks;
  });

  useEffect(() => {
    const handleTouchStart = (e: TouchEvent) => {
      skipRef.current = isTextInput(e.target);
      const [x, y] = getTouchXY(e.touches);
      startXRef.current = x;
      startYRef.current = y;
    };

    const handleTouchEnd = (e: TouchEvent) => {
      if (skipRef.current) return;
      const [endX, endY] = getTouchXY(e.changedTouches);
      const dx = endX - startXRef.current;
      const dy = endY - startYRef.current;
      const absDx = Math.abs(dx);
      const absDy = Math.abs(dy);

      if (absDx > threshold && absDx > absDy) {
        if (dx < 0) callbacksRef.current.onSwipeLeft?.();
        else callbacksRef.current.onSwipeRight?.();
      } else if (absDy > threshold && absDy > absDx) {
        if (dy > 0) callbacksRef.current.onSwipeDown?.();
        else callbacksRef.current.onSwipeUp?.();
      }
    };

    document.addEventListener("touchstart", handleTouchStart, { passive: true });
    document.addEventListener("touchend", handleTouchEnd, { passive: true });
    return () => {
      document.removeEventListener("touchstart", handleTouchStart);
      document.removeEventListener("touchend", handleTouchEnd);
    };
  }, [threshold]);
}

export function useEdgeSwipe(callback: () => void, edgeWidth = 20) {
  const callbackRef = useRef(callback);
  const startXRef = useRef(0);
  const startYRef = useRef(0);

  useEffect(() => {
    callbackRef.current = callback;
  });

  useEffect(() => {
    const handleTouchStart = (e: TouchEvent) => {
      const [x, y] = getTouchXY(e.touches);
      startXRef.current = x;
      startYRef.current = y;
    };

    const handleTouchEnd = (e: TouchEvent) => {
      if (startXRef.current > edgeWidth) return;
      const [endX, endY] = getTouchXY(e.changedTouches);
      const dx = endX - startXRef.current;
      const dy = endY - startYRef.current;
      if (dx > 50 && Math.abs(dy) < Math.abs(dx)) {
        callbackRef.current();
      }
    };

    document.addEventListener("touchstart", handleTouchStart, { passive: true });
    document.addEventListener("touchend", handleTouchEnd, { passive: true });
    return () => {
      document.removeEventListener("touchstart", handleTouchStart);
      document.removeEventListener("touchend", handleTouchEnd);
    };
  }, [edgeWidth]);
}
