import { useLayoutEffect, useRef, type RefObject } from "react";
import { createPortal } from "react-dom";
import { useModalNavigation } from "@/hooks/useModalNavigation";
import { usePressFeedback } from "@/hooks/usePressFeedback";

function SpeedOption({
  rate,
  selected,
  onSelect,
}: {
  rate: number;
  selected: boolean;
  onSelect: (rate: number) => void;
}) {
  const press = usePressFeedback();
  return (
    <button
      type="button"
      className="lesson-speed-option"
      {...press.props}
      aria-pressed={selected}
      aria-label={`${rate} 倍速`}
      onClick={(event) => {
        if (!press.shouldCancel(event)) onSelect(rate);
      }}
    >
      {rate}
      <span>×</span>
    </button>
  );
}

export default function LessonSpeedPopover({
  anchor,
  value,
  onSelect,
  onClose,
  portalRoot,
}: {
  anchor: RefObject<HTMLButtonElement | null>;
  value: number;
  onSelect: (rate: number) => void;
  onClose: () => void;
  portalRoot?: Element;
}) {
  const panel = useRef<HTMLDivElement | null>(null);
  const backdropPress = usePressFeedback();
  useModalNavigation(panel, true, onClose);

  useLayoutEffect(() => {
    const position = () => {
      const target = anchor.current;
      const popup = panel.current;
      if (!target || !popup) return;
      const rect = target.getBoundingClientRect();
      const viewport = window.visualViewport;
      const viewLeft = viewport?.offsetLeft ?? 0;
      const viewTop = viewport?.offsetTop ?? 0;
      const viewRight = viewLeft + (viewport?.width ?? innerWidth);
      const viewBottom = viewTop + (viewport?.height ?? innerHeight);
      const left = Math.max(
        viewLeft + 16,
        Math.min(rect.right - popup.offsetWidth, viewRight - popup.offsetWidth - 16),
      );
      const above = rect.bottom + 10 + popup.offsetHeight > viewBottom - 12;
      popup.style.left = `${left}px`;
      popup.style.top = `${above ? Math.max(viewTop + 12, rect.top - popup.offsetHeight - 10) : rect.bottom + 10}px`;
      popup.style.setProperty(
        "--anchor-x",
        `${Math.max(16, Math.min(rect.left + rect.width / 2 - left - 5, popup.offsetWidth - 26))}px`,
      );
      popup.dataset.side = above ? "above" : "below";
    };
    position();
    window.addEventListener("resize", position);
    window.addEventListener("scroll", position, true);
    window.visualViewport?.addEventListener("resize", position);
    return () => {
      window.removeEventListener("resize", position);
      window.removeEventListener("scroll", position, true);
      window.visualViewport?.removeEventListener("resize", position);
    };
  }, [anchor]);

  return createPortal(
    <div className="lesson-speed-overlay">
      <button
        type="button"
        className="lesson-speed-backdrop"
        aria-label="关闭倍速选择"
        tabIndex={-1}
        {...backdropPress.props}
        onClick={(event) => {
          if (!backdropPress.shouldCancel(event)) onClose();
        }}
      />
      <div
        className="lesson-speed-popover"
        ref={panel}
        role="dialog"
        aria-modal="true"
        aria-label="播放倍速"
        tabIndex={-1}
      >
        {[0.75, 1, 1.25, 1.5, 2].map((rate) => (
          <SpeedOption key={rate} rate={rate} selected={value === rate} onSelect={onSelect} />
        ))}
      </div>
    </div>,
    portalRoot ?? document.body,
  );
}
