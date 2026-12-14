import { useCallback, useEffect, useState } from "react";

import {
  getRunCount,
  isFirstRun as checkFirstRun,
  markRun,
  markRunIncrement,
} from "@/utils/firstRun";

export interface UseFirstRunOptions {
  /** Automatically mark the key as run when the component mounts. Default: false. */
  markOnMount?: boolean;
  /**
   * "First N runs" mode: keep reporting `isFirstRun: true` while the key's
   * run count is below this number, and count each `markDone()`.
   * Default (undefined): classic once-ever first-run behavior.
   */
  maxRuns?: number;
}

export interface UseFirstRunResult {
  /**
   * Snapshot taken at mount time: "should this run show the first-run UI?".
   * Stays stable for this component's whole lifetime — even after
   * `markDone()` — so one-time UI (onboarding hints, "new" badges) does not
   * flicker away mid-session. It only flips to `false` on a later mount once
   * the key was marked (or, with `maxRuns`, once the run count reached it).
   */
  isFirstRun: boolean;
  /**
   * Persist the run marker (incrementing the run count in `maxRuns` mode).
   * Later mounts see `isFirstRun: false` once the marker/count is reached.
   */
  markDone: () => void;
}

/**
 * Hook wrapper around the first-run markers in `utils/firstRun`.
 *
 * Page example — mark on mount, show a one-time guide on the first open:
 * ```tsx
 * const { isFirstRun } = useFirstRun("page:scenes", { markOnMount: true });
 * ```
 *
 * Feature example — mark only when the user actually uses the feature:
 * ```tsx
 * const { isFirstRun, markDone } = useFirstRun("feature:voice_chat");
 * // show a "new" badge while isFirstRun; call markDone() on first real use
 * ```
 *
 * First-N-runs example — show a hint during the first 3 uses after install:
 * ```tsx
 * const { isFirstRun, markDone } = useFirstRun("feature:swipe_hint", { maxRuns: 3 });
 * ```
 */
export function useFirstRun(key: string, options: UseFirstRunOptions = {}): UseFirstRunResult {
  const { markOnMount = false, maxRuns } = options;

  const shouldShow = (k: string) => (maxRuns == null ? checkFirstRun(k) : getRunCount(k) < maxRuns);

  // Snapshot at mount; re-snapshot if the key changes mid-lifetime
  // (render-phase state adjustment, per React docs).
  const [state, setState] = useState(() => ({ key, isFirst: shouldShow(key) }));
  if (state.key !== key) {
    setState({ key, isFirst: shouldShow(key) });
  }

  useEffect(() => {
    if (!markOnMount) return;
    if (maxRuns == null) markRun(key);
    else markRunIncrement(key);
  }, [key, markOnMount, maxRuns]);

  const markDone = useCallback(() => {
    if (maxRuns == null) markRun(key);
    else markRunIncrement(key);
  }, [key, maxRuns]);

  return { isFirstRun: state.isFirst, markDone };
}
