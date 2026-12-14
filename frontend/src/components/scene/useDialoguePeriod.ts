import { useEffect, useState } from "react";
import { DIALOGUE_LIGHTING, dialoguePeriodAt } from "./dialogueLighting";

/** Swap the room and its lighting together, after the new background is decoded. */
export function useDialoguePeriod() {
  const [period, setPeriod] = useState(dialoguePeriodAt);

  useEffect(() => {
    let active = true;
    const refresh = () => {
      if (document.hidden) return;
      const next = dialoguePeriodAt();
      if (next === period) return;
      const image = new Image();
      image.src = DIALOGUE_LIGHTING[next].background;
      void image.decode().then(
        () => {
          if (active && dialoguePeriodAt() === next) setPeriod(next);
        },
        () => {}, // Keep the previous room and matching light if loading fails.
      );
    };
    refresh();
    const timer = window.setInterval(refresh, 30_000);
    document.addEventListener("visibilitychange", refresh);
    window.addEventListener("focus", refresh);
    return () => {
      active = false;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", refresh);
      window.removeEventListener("focus", refresh);
    };
  }, [period]);

  return period;
}
