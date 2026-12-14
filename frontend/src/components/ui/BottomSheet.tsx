import { useEffect, useId, useLayoutEffect, useRef, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useModalNavigation } from "@/hooks/useModalNavigation";
import UIIcon from "./UIIcon";
import PressButton from "./PressButton";
import type { CSSProperties } from "react";

/** 统一弹层外壳：系统返回、焦点约束、滚动锁和安全区。选择与保存由业务负责。 */
export default function BottomSheet({
  title,
  onClose,
  children,
  footer,
  className = "",
  presentation = "sheet",
  pending = false,
  onBack,
  headerAction,
  showClose = true,
  backdropStyle,
  inactive = false,
  scrollKey,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
  className?: string;
  presentation?: "sheet" | "page";
  pending?: boolean;
  onBack?: () => void;
  headerAction?: ReactNode;
  showClose?: boolean;
  backdropStyle?: CSSProperties;
  inactive?: boolean;
  /** Navigation entry: new entries start at the top; returning restores their position. */
  scrollKey?: number | string;
}) {
  const id = useId();
  const panel = useRef<HTMLDivElement>(null);
  const body = useRef<HTMLDivElement>(null);
  const positions = useRef(new Map<number | string, number>());
  const backdropReady = useRef(false);
  useEffect(() => {
    const timer = window.setTimeout(() => {
      backdropReady.current = true;
    }, 300);
    return () => window.clearTimeout(timer);
  }, []);
  useLayoutEffect(() => {
    if (scrollKey !== undefined && body.current)
      body.current.scrollTop = positions.current.get(scrollKey) ?? 0;
  }, [scrollKey]);
  useModalNavigation(panel, true, pending ? undefined : (onBack ?? onClose));
  return createPortal(
    <div
      className={`ui-sheet-backdrop ui-sheet-backdrop--${presentation}`}
      style={backdropStyle}
      aria-hidden={inactive || undefined}
      inert={inactive}
      onClick={(event) => {
        event.stopPropagation();
        if (event.target === event.currentTarget && backdropReady.current && !pending) onClose();
      }}
    >
      <div
        ref={panel}
        className={`ui-sheet ui-sheet--${presentation} ${className}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby={id}
        tabIndex={-1}
        onClick={(e) => e.stopPropagation()}
      >
        {presentation === "sheet" && <div className="ui-sheet-handle" aria-hidden="true" />}
        <header className="ui-sheet-header">
          {presentation === "page" && (
            <PressButton
              type="button"
              className="ui-icon-button"
              aria-label="返回"
              onClick={onBack ?? onClose}
              disabled={pending}
            >
              <UIIcon name="back" />
            </PressButton>
          )}
          <h2 id={id}>{title}</h2>
          {headerAction}
          {showClose && (
            <PressButton
              type="button"
              className="ui-icon-button"
              aria-label="关闭"
              onClick={onClose}
              disabled={pending}
            >
              <UIIcon name="close" />
            </PressButton>
          )}
        </header>
        <div
          key={scrollKey}
          ref={body}
          className="ui-sheet-body"
          onScroll={
            scrollKey === undefined
              ? undefined
              : (event) => positions.current.set(scrollKey, event.currentTarget.scrollTop)
          }
        >
          {children}
        </div>
        {footer && <footer className="ui-sheet-footer">{footer}</footer>}
      </div>
    </div>,
    document.body,
  );
}
