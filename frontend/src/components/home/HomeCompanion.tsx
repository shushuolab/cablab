import { useEffect, useRef, useState } from "react";
import type { MascotId } from "@/types/mascot";
import { useMascotStore } from "@/stores/mascot";
import { usePressFeedback } from "@/hooks/usePressFeedback";
import MascotArt from "./MascotArt";

const GREETINGS: Record<MascotId, Keyframe[]> = {
  fold: [
    { transform: "rotate(0)" },
    { transform: "translateY(-3px) rotate(-8deg)", offset: 0.3 },
    { transform: "rotate(5deg)", offset: 0.6 },
    { transform: "rotate(-3deg)", offset: 0.8 },
    { transform: "rotate(0)" },
  ],
  glyph: [
    { transform: "translateY(0) rotate(0)" },
    { transform: "translateY(-9px) rotate(-5deg)", offset: 0.35 },
    { transform: "translateY(-2px) rotate(4deg)", offset: 0.65 },
    { transform: "translateY(0) rotate(0)" },
  ],
  hollow: [
    { transform: "scale(1) translateY(0)" },
    { transform: "scale(1.06, 0.9) translateY(2px)", offset: 0.2 },
    { transform: "scale(0.97, 1.04) translateY(-7px)", offset: 0.5 },
    { transform: "scale(1.03, 0.97)", offset: 0.8 },
    { transform: "scale(1) translateY(0)" },
  ],
};

/** 首页形象：独立的动作层不移动点击范围，也不接管主卡的左右滑动。 */
export default function HomeCompanion({ onOpen }: { onOpen?: () => void }) {
  const selected = useMascotStore((state) => state.selected);
  const button = useRef<HTMLButtonElement>(null);
  const art = useRef<HTMLSpanElement>(null);
  const greeting = useRef<Animation | null>(null);
  const press = usePressFeedback();
  const [active, setActive] = useState(
    () => !document.hidden && !matchMedia("(prefers-reduced-motion: reduce)").matches,
  );

  useEffect(() => {
    let inView = true;
    const reduced = matchMedia("(prefers-reduced-motion: reduce)");
    const update = () => {
      const running = inView && !document.hidden && !reduced.matches;
      setActive(running);
      if (!running) greeting.current?.cancel();
    };
    const observer = new IntersectionObserver(
      ([entry]) => {
        inView = entry?.isIntersecting ?? false;
        update();
      },
      { threshold: 0.1 },
    );
    if (button.current) observer.observe(button.current);
    document.addEventListener("visibilitychange", update);
    reduced.addEventListener("change", update);
    return () => {
      observer.disconnect();
      document.removeEventListener("visibilitychange", update);
      reduced.removeEventListener("change", update);
      greeting.current?.cancel();
    };
  }, []);
  useEffect(() => () => greeting.current?.cancel(), [selected]);

  return (
    <button
      {...press.props}
      ref={button}
      type="button"
      className="home-companion"
      data-mascot={selected}
      data-motion={active ? "running" : "paused"}
      aria-label={onOpen ? "目标对话：调整知识点与学习偏好" : "和学习伙伴打个招呼"}
      onClick={(event) => {
        if (press.shouldCancel(event)) return;
        if (onOpen) {
          onOpen();
          return;
        }
        if (!active || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
        greeting.current?.cancel();
        greeting.current =
          art.current?.animate(GREETINGS[selected], { duration: 620, easing: "ease-in-out" }) ??
          null;
      }}
    >
      <span key={selected} ref={art} className="home-companion-art" aria-hidden="true">
        <MascotArt />
      </span>
      {onOpen && (
        <span key={`chat-${selected}`} className="home-companion-chat" aria-hidden="true">
          <svg viewBox="0 0 36 30" fill="none">
            <path
              className="home-companion-chat-outline"
              d="M12 3h12c5 0 8 3 8 8v3c0 5-3 8-8 8h-8l-7 5 1-6c-4-1-6-3-6-7v-3c0-5 3-8 8-8Z"
              stroke="currentColor"
              strokeWidth="1.5"
              strokeLinejoin="round"
            />
            <g fill="currentColor">
              <circle cx="12" cy="12.5" r="1.25" />
              <circle cx="18" cy="12.5" r="1.25" />
              <circle cx="24" cy="12.5" r="1.25" />
            </g>
          </svg>
        </span>
      )}
    </button>
  );
}
