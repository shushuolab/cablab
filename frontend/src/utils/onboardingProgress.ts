import { isFirstRun, markRuns, resetRun } from "./firstRun.ts";
import { GUIDE_IDS, GUIDE_KEYS } from "./onboardingState.ts";

const LEGACY_KEY = "cablab_onboarding_v2";

export function handledGuides() {
  return GUIDE_IDS.filter((id) => !isFirstRun(GUIDE_KEYS[id]));
}
export function migrateGuideProgress(): void {
  try {
    localStorage.removeItem("cablab_onboarding_progress");
    resetRun("feature:onboarding_home");
    const legacyRaw = localStorage.getItem(LEGACY_KEY);
    if (!legacyRaw) return;
    const legacy = JSON.parse(legacyRaw);
    const keys = GUIDE_IDS.filter(
      (id) => id !== "next" && ["completed", "dismissed"].includes(legacy?.statuses?.[id]),
    ).map((id) => GUIDE_KEYS[id]);
    if (markRuns(keys)) localStorage.removeItem(LEGACY_KEY);
  } catch {
    // Existing hints also work when browser storage is unavailable.
  }
}
