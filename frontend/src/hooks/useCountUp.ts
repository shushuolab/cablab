/**
 * useCountUp — animate a number from 0 to `target` once `active` flips true.
 *
 * Used for the mastery hero stats. Respects prefers-reduced-motion and
 * falls back to the final value immediately.
 */

import { useEffect, useState } from "react";

export function useCountUp(target: number, active: boolean, duration = 800): number {
  const [value, setValue] = useState(0);

  useEffect(() => {
    if (!active) return;
    const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    if (reduce) {
      // Defer to keep setState out of the synchronous effect body (lint rule).
      const id = window.setTimeout(() => setValue(target), 0);
      return () => window.clearTimeout(id);
    }
    let raf = 0;
    const t0 = performance.now();
    const tick = (t: number) => {
      const p = Math.min(1, (t - t0) / duration);
      const eased = 1 - Math.pow(1 - p, 3);
      setValue(Math.round(target * eased));
      if (p < 1) raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [target, active, duration]);

  return value;
}
