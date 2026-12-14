import { create } from "zustand";
import { isFirstRun, markRun, subscribeFirstRun } from "../utils/firstRun.ts";
import { handledGuides, migrateGuideProgress } from "../utils/onboardingProgress.ts";
import { GUIDE_KEYS, type GuideCandidate, type GuideId } from "../utils/onboardingState.ts";

interface OnboardingState {
  /** Reactive projection of firstRun, not an independently persisted first-use record. */
  handled: GuideId[];
  candidates: GuideCandidate[];
  active: string | null;
  availableAt: number;
  usedGroups: string[];
  register: (candidate: GuideCandidate) => void;
  unregister: (token: string) => void;
  activate: (token: string | null) => void;
  finish: (id: GuideId) => void;
  clearRuntime: () => void;
}
migrateGuideProgress();
export const useOnboardingStore = create<OnboardingState>((set) => ({
  handled: handledGuides(),
  candidates: [],
  active: null,
  availableAt: 0,
  usedGroups: [],
  register: (candidate) =>
    set((s) => ({
      candidates: [...s.candidates.filter((c) => c.token !== candidate.token), candidate],
    })),
  unregister: (token) =>
    set((s) => ({
      candidates: s.candidates.filter((c) => c.token !== token),
      active: s.active === token ? null : s.active,
    })),
  activate: (active) =>
    set((s) => {
      const candidate = s.candidates.find((c) => c.token === active);
      const group =
        candidate?.floating && candidate.group
          ? `${candidate.group}::${candidate.token}`
          : undefined;
      return {
        active,
        usedGroups:
          group && !s.usedGroups.includes(group) ? [...s.usedGroups, group] : s.usedGroups,
      };
    }),
  finish: (id) => {
    if (!isFirstRun(GUIDE_KEYS[id])) return;
    markRun(GUIDE_KEYS[id]);
    set({ active: null, availableAt: Date.now() + 800 });
  },
  clearRuntime: () =>
    set({ candidates: [], active: null, usedGroups: [], availableAt: Date.now() + 800 }),
}));
// Direct firstRun calls (including selective resets) update mounted guide components too.
subscribeFirstRun(() =>
  useOnboardingStore.setState((s) => {
    const handled = handledGuides();
    if (handled.length === s.handled.length && handled.every((id, i) => id === s.handled[i]))
      return s;
    const active = s.candidates.find((candidate) => candidate.token === s.active);
    return {
      handled,
      ...(active && handled.includes(active.id)
        ? { active: null, availableAt: Date.now() + 800 }
        : {}),
    };
  }),
);
export const completeGuide = (id: GuideId) => useOnboardingStore.getState().finish(id);
