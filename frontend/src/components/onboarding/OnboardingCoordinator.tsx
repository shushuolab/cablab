import { useEffect } from "react";
import { useLocation } from "react-router-dom";
import { useOnboardingStore } from "@/stores/onboarding";
import { useAuthStore } from "@/stores/auth";
import { chooseCandidate } from "@/utils/onboardingState";

const BLOCKERS =
  '[role="dialog"]:not([data-onboarding] *), [aria-modal="true"]:not([data-onboarding] *), .lesson-picker-overlay, .lesson-time-dialog-backdrop, .alert-dialog-backdrop, .lesson-modal-overlay, .loading-overlay, .recording-overlay, .sheet-overlay, .error-banner, [data-guide-busy="true"]';
export default function OnboardingCoordinator() {
  const location = useLocation();
  const userId = useAuthStore((s) => s.user?.id);
  useEffect(() => {
    // Account changes invalidate runtime candidates, but retain device progress.
    useOnboardingStore.getState().clearRuntime();
  }, [userId]);
  useEffect(() => {
    const tick = () => {
      const s = useOnboardingStore.getState();
      const focused = document.activeElement;
      const keyboard =
        focused?.matches('textarea, input:not([type="button"]):not([type="range"])') ?? false;
      const blocked = document.hidden || !!document.querySelector(BLOCKERS);
      const eligible = s.candidates.filter((c) => !keyboard || !c.floating);
      const current = eligible.find(
        (c) => c.token === s.active && c.route === location.key && !s.handled.includes(c.id),
      );
      const next =
        current && !blocked
          ? current
          : chooseCandidate(
              eligible,
              s.handled,
              location.key,
              blocked,
              s.availableAt,
              Date.now(),
              s.usedGroups,
            );
      if ((next?.token ?? null) !== s.active) s.activate(next?.token ?? null);
    };
    const timer = window.setInterval(tick, 100);
    return () => {
      clearInterval(timer);
      useOnboardingStore.getState().clearRuntime();
    };
  }, [location.key, userId]);
  return null;
}
