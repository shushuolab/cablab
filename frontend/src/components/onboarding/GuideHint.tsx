import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useLocation } from "react-router-dom";
import { useOnboardingStore } from "@/stores/onboarding";
import type { GuideId } from "@/utils/onboardingState";
import { onBackPress } from "@/utils/backIntercept";
import { guidePlacement } from "@/utils/onboardingLayout";
import { iconForGuide } from "@/utils/guideIcons";
import GuideIcon from "./GuideIcon";

/** Includes clipping by nested scroll containers, not only the viewport. */
function visibleElement(el: HTMLElement): boolean {
  if (el.closest('[inert], [aria-hidden="true"]') || el.matches(":disabled")) return false;
  const r = el.getBoundingClientRect();
  const viewport = window.visualViewport;
  let top = viewport?.offsetTop ?? 0;
  let bottom = top + (viewport?.height ?? window.innerHeight);
  let left = viewport?.offsetLeft ?? 0;
  let right = left + (viewport?.width ?? window.innerWidth);
  for (let p: HTMLElement | null = el; p; p = p.parentElement) {
    const style = getComputedStyle(p);
    if (style.visibility === "hidden" || style.display === "none" || style.opacity === "0")
      return false;
    if (
      p !== el &&
      /(auto|scroll|hidden|clip)/.test(style.overflow + style.overflowY + style.overflowX)
    ) {
      const pr = p.getBoundingClientRect();
      top = Math.max(top, pr.top);
      bottom = Math.min(bottom, pr.bottom);
      left = Math.max(left, pr.left);
      right = Math.min(right, pr.right);
    }
  }
  return (
    r.width > 0 &&
    r.height > 0 &&
    r.top >= top - 1 &&
    r.bottom <= bottom + 1 &&
    r.left >= left - 1 &&
    r.right <= right + 1
  );
}
export interface GuideHintProps {
  id: GuideId;
  title: string;
  children: React.ReactNode;
  target?: string;
  enabled?: boolean;
  priority?: number;
  group?: string;
  spotlight?: boolean;
  compact?: boolean;
}
export default function GuideHint({
  id,
  title,
  children,
  target,
  enabled = true,
  priority = 10,
  group,
  spotlight = false,
  compact = false,
}: GuideHintProps) {
  const token = useId();
  const location = useLocation();
  const route = location.key;
  const ref = useRef<HTMLDivElement>(null);
  const active = useOnboardingStore((s) => s.active === token);
  const done = useOnboardingStore((s) => s.handled.includes(id));
  const [rect, setRect] = useState<DOMRect | null>(null);
  const register = useOnboardingStore((s) => s.register);
  const unregister = useOnboardingStore((s) => s.unregister);
  const finish = useOnboardingStore((s) => s.finish);
  useEffect(() => {
    if (!enabled || done) return;
    let registered = false;
    const check = () => {
      const el = target
        ? [...document.querySelectorAll<HTMLElement>(target)].find(visibleElement)
        : ref.current;
      const visible = !!el && visibleElement(el);
      if (
        visible &&
        (!registered || !useOnboardingStore.getState().candidates.some((c) => c.token === token))
      ) {
        registered = true;
        register({ token, id, route, priority, floating: !!target, group });
      } else if (!visible && registered) {
        registered = false;
        unregister(token);
      }
      if (visible && target) {
        const r = el.getBoundingClientRect();
        setRect((old) =>
          old &&
          old.top === r.top &&
          old.left === r.left &&
          old.width === r.width &&
          old.height === r.height
            ? old
            : r,
        );
      }
    };
    check();
    // Also catches card animation settling, late async content and keyboard resize.
    const timer = window.setInterval(check, 200);
    window.addEventListener("scroll", check, true);
    window.visualViewport?.addEventListener("resize", check);
    window.visualViewport?.addEventListener("scroll", check);
    return () => {
      clearInterval(timer);
      unregister(token);
      window.removeEventListener("scroll", check, true);
      window.visualViewport?.removeEventListener("resize", check);
      window.visualViewport?.removeEventListener("scroll", check);
    };
  }, [enabled, done, target, token, id, route, priority, group, register, unregister]);
  const dismiss = () => finish(id);
  useEffect(() => {
    if (!active) return;
    return onBackPress(() => {
      finish(id);
      return true;
    });
  }, [active, id, finish]);
  if (done || !enabled) return null;
  const content = (
    <>
      {!compact && (
        <span className="guide-feature-icon">
          <GuideIcon name={iconForGuide(id)} size={18} />
        </span>
      )}
      <div className="guide-hint-copy">
        <strong id={`${token}-title`} hidden={compact}>
          {title}
        </strong>
        <div>{children}</div>
      </div>
      <button
        type="button"
        className="guide-close"
        aria-label={`关闭${title}引导`}
        onClick={dismiss}
      >
        <span aria-hidden="true">×</span>
      </button>
    </>
  );
  if (!target)
    return (
      <div className="guide-slot">
        <div ref={ref} className="guide-anchor" />
        {active && (
          <aside className="guide-inline" data-onboarding="hint" aria-labelledby={`${token}-title`}>
            {content}
          </aside>
        )}
      </div>
    );
  return active && rect
    ? createPortal(
        <FloatingHint
          rect={rect}
          titleId={`${token}-title`}
          spotlight={spotlight}
          compact={compact}
        >
          {content}
        </FloatingHint>,
        document.body,
      )
    : null;
}
function FloatingHint({
  rect,
  titleId,
  spotlight,
  compact,
  children,
}: {
  rect: DOMRect;
  titleId: string;
  spotlight: boolean;
  compact: boolean;
  children: React.ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [height, setHeight] = useState(compact ? 60 : 180);
  useLayoutEffect(() => {
    if (!ref.current) return;
    const observer = new ResizeObserver(() => {
      if (ref.current) setHeight(ref.current.offsetHeight);
    });
    observer.observe(ref.current);
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    // Avoid covering or stealing focus from a user already interacting.
    if (previous !== document.body && previous?.matches(":focus-visible"))
      ref.current?.focus({ preventScroll: true });
    return () => {
      if (document.activeElement === document.body && previous?.isConnected)
        previous.focus({ preventScroll: true });
    };
  }, []);
  const [viewport, setViewport] = useState(readViewport);
  useEffect(() => {
    const update = () => setViewport(readViewport());
    window.addEventListener("resize", update);
    window.visualViewport?.addEventListener("resize", update);
    window.visualViewport?.addEventListener("scroll", update);
    return () => {
      window.removeEventListener("resize", update);
      window.visualViewport?.removeEventListener("resize", update);
      window.visualViewport?.removeEventListener("scroll", update);
    };
  }, []);
  const place = guidePlacement(rect, height, viewport, compact ? 312 : 336);
  return (
    <div className="guide-floating-root" data-onboarding="hint">
      {!compact && (
        <div
          className={`guide-target-ring${spotlight ? " is-emphasized" : ""}`}
          style={{
            top: rect.top - 4,
            left: rect.left - 4,
            width: rect.width + 8,
            height: rect.height + 8,
          }}
        />
      )}
      <span
        className={`guide-pointer is-${place.side}`}
        aria-hidden="true"
        style={{
          left: place.arrowX,
          top: place.side === "above" ? place.top + place.height - 5 : place.top - 4,
        }}
      />
      <div
        ref={ref}
        tabIndex={-1}
        role="dialog"
        aria-labelledby={titleId}
        className={`guide-floating${compact ? " is-compact" : ""}`}
        style={{ width: place.width, maxHeight: place.maxHeight, left: place.left, top: place.top }}
      >
        {children}
      </div>
    </div>
  );
}
function readViewport() {
  const view = window.visualViewport;
  return {
    left: view?.offsetLeft ?? 0,
    top: view?.offsetTop ?? 0,
    width: view?.width ?? window.innerWidth,
    height: view?.height ?? window.innerHeight,
  };
}
