import { useLayoutEffect, useRef } from "react";
import { swipeDestination } from "@/utils/onboardingSwipe";

/** Native scroll-snap keeps both cards visible during a drag and commits only after settling. */
export function useGoalCarousel(ids: string[], selectedId: string, onSelect: (id: string) => void) {
  const ref = useRef<HTMLDivElement>(null);
  const onSelectRef = useRef(onSelect);
  const previousIds = useRef<string | null>(null);
  const key = JSON.stringify(ids);
  useLayoutEffect(() => {
    onSelectRef.current = onSelect;
  });
  useLayoutEffect(() => {
    const track = ref.current;
    if (!track) return;
    const slides = [...track.children].filter(
      (node): node is HTMLElement => node instanceof HTMLElement,
    );
    if (!slides.length) return;
    const selectedIndex = Math.max(
      0,
      slides.findIndex((slide) => slide.dataset.goalId === selectedId),
    );
    let timer: ReturnType<typeof setTimeout> | undefined;
    let moving = false;
    let touching = false;
    let touchStart: { x: number; y: number; index: number } | null = null;
    let suppressClick = false;
    let mouse: {
      id: number;
      x: number;
      y: number;
      left: number;
      index: number;
      started: number;
      dragging: boolean;
    } | null = null;
    let width = track.clientWidth;
    const reduced = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
    const nearest = () => {
      let index = 0;
      for (let i = 1; i < slides.length; i++) {
        if (
          Math.abs(slides[i]!.offsetLeft - track.scrollLeft) <
          Math.abs(slides[index]!.offsetLeft - track.scrollLeft)
        )
          index = i;
      }
      return index;
    };
    const height = () => {
      const step = (slides[1]?.offsetLeft ?? width) || 1;
      const position = Math.max(0, Math.min(slides.length - 1, track.scrollLeft / step));
      const a = Math.floor(position),
        b = Math.ceil(position);
      const first = slides[a]!.getBoundingClientRect().height;
      const last = slides[b]!.getBoundingClientRect().height;
      const next = first + (last - first) * (position - a);
      if (Math.abs((parseFloat(track.style.height) || 0) - next) > 0.25)
        track.style.height = `${next}px`;
    };
    const scrollTo = (index: number, instant = false) => {
      const slide = slides[Math.max(0, Math.min(slides.length - 1, index))];
      if (slide)
        track.scrollTo({
          left: slide.offsetLeft,
          behavior: instant || reduced() ? "instant" : "smooth",
        });
    };
    const commit = () => {
      clearTimeout(timer);
      if (touching || mouse) return;
      const index = nearest();
      if (Math.abs(track.scrollLeft - slides[index]!.offsetLeft) > 1) {
        scrollTo(index);
        return;
      }
      moving = false;
      height();
      const id = slides[index]!.dataset.goalId;
      if (id && id !== selectedId) onSelectRef.current(id);
    };
    const schedule = () => {
      clearTimeout(timer);
      timer = setTimeout(commit, 120);
    };
    const onScroll = () => {
      // Resizing a mandatory snap container mid-pan can make WebView re-snap backwards.
      // Keep its height fixed until the destination card has settled.
      moving = true;
      schedule();
    };
    const onTouchStart = (event: TouchEvent) => {
      if (event.touches.length !== 1) {
        onTouchCancel();
        return;
      }
      const point = event.touches[0];
      if (!point) return;
      touching = true;
      suppressClick = false;
      touchStart = { x: point.clientX, y: point.clientY, index: nearest() };
      clearTimeout(timer);
    };
    const onTouchMove = (event: TouchEvent) => {
      const point = event.touches[0];
      if (
        touchStart &&
        point &&
        Math.hypot(point.clientX - touchStart.x, point.clientY - touchStart.y) > 10
      )
        suppressClick = true;
    };
    const onTouchEnd = (event: TouchEvent) => {
      if (event.touches.length) return;
      touching = false;
      touchStart = null;
      schedule();
    };
    const onTouchCancel = () => {
      touching = false;
      suppressClick = true;
      if (touchStart) scrollTo(touchStart.index, true);
      touchStart = null;
      if (!moving && !touching && !mouse) height();
      schedule();
    };
    const onPointerDown = (event: PointerEvent) => {
      suppressClick = false;
      if (event.pointerType !== "mouse" || event.button !== 0) return;
      mouse = {
        id: event.pointerId,
        x: event.clientX,
        y: event.clientY,
        left: track.scrollLeft,
        index: nearest(),
        started: performance.now(),
        dragging: false,
      };
    };
    const onPointerMove = (event: PointerEvent) => {
      if (!mouse || mouse.id !== event.pointerId) return;
      const dx = event.clientX - mouse.x,
        dy = event.clientY - mouse.y;
      if (!mouse.dragging && Math.abs(dx) > 10 && Math.abs(dx) > Math.abs(dy) * 1.25) {
        mouse.dragging = true;
        suppressClick = true;
        track.dataset.dragging = "true";
        track.setPointerCapture(event.pointerId);
      }
      if (mouse.dragging) {
        event.preventDefault();
        track.scrollLeft = mouse.left - dx;
      }
    };
    const releaseMouse = () => {
      const active = mouse;
      mouse = null;
      delete track.dataset.dragging;
      if (active && track.hasPointerCapture(active.id)) track.releasePointerCapture(active.id);
      return active;
    };
    const onPointerUp = (event: PointerEvent) => {
      if (!mouse || mouse.id !== event.pointerId) return;
      const active = releaseMouse();
      if (active?.dragging) {
        scrollTo(
          swipeDestination(
            active.index,
            slides.length,
            event.clientX - active.x,
            event.clientY - active.y,
            performance.now() - active.started,
            width,
          ),
        );
        schedule();
      }
    };
    const onPointerCancel = () => {
      suppressClick = true;
      const active = releaseMouse();
      if (active?.dragging) scrollTo(active.index, true);
    };
    const onLostCapture = (event: PointerEvent) => {
      if (event.target !== track || !mouse) return;
      onPointerCancel();
      schedule();
    };
    const onClick = (event: MouseEvent) => {
      if (!suppressClick || event.detail === 0) return;
      suppressClick = false;
      event.preventDefault();
      event.stopPropagation();
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.target !== track || !["ArrowLeft", "ArrowRight"].includes(event.key)) return;
      event.preventDefault();
      scrollTo(nearest() + (event.key === "ArrowRight" ? 1 : -1));
      schedule();
    };
    track.addEventListener("scroll", onScroll, { passive: true });
    track.addEventListener("scrollend", commit);
    track.addEventListener("touchstart", onTouchStart, { passive: true });
    track.addEventListener("touchmove", onTouchMove, { passive: true });
    track.addEventListener("touchend", onTouchEnd, { passive: true });
    track.addEventListener("touchcancel", onTouchCancel, { passive: true });
    track.addEventListener("pointerdown", onPointerDown);
    track.addEventListener("pointercancel", onPointerCancel);
    track.addEventListener("lostpointercapture", onLostCapture);
    track.addEventListener("click", onClick, true);
    track.addEventListener("keydown", onKey);
    window.addEventListener("pointermove", onPointerMove);
    window.addEventListener("pointerup", onPointerUp);
    const resize = new ResizeObserver(() => {
      if (width !== track.clientWidth) {
        width = track.clientWidth;
        releaseMouse();
        touching = false;
        touchStart = null;
        moving = false;
        scrollTo(selectedIndex, true);
      }
      if (!moving && !touching && !mouse) height();
    });
    resize.observe(track);
    slides.forEach((slide) => resize.observe(slide));
    scrollTo(selectedIndex, previousIds.current !== key);
    previousIds.current = key;
    height();
    return () => {
      clearTimeout(timer);
      resize.disconnect();
      releaseMouse();
      track.removeEventListener("scroll", onScroll);
      track.removeEventListener("scrollend", commit);
      track.removeEventListener("touchstart", onTouchStart);
      track.removeEventListener("touchmove", onTouchMove);
      track.removeEventListener("touchend", onTouchEnd);
      track.removeEventListener("touchcancel", onTouchCancel);
      track.removeEventListener("pointerdown", onPointerDown);
      track.removeEventListener("pointercancel", onPointerCancel);
      track.removeEventListener("lostpointercapture", onLostCapture);
      track.removeEventListener("click", onClick, true);
      track.removeEventListener("keydown", onKey);
      window.removeEventListener("pointermove", onPointerMove);
      window.removeEventListener("pointerup", onPointerUp);
    };
  }, [key, selectedId]);
  return ref;
}
