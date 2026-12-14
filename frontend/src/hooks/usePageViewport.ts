import { useLayoutEffect, useState, type CSSProperties } from "react";

/** Full page overlays follow Android's visible viewport, including the keyboard. */
export function usePageViewport() {
  const [style, setStyle] = useState<CSSProperties>();
  useLayoutEffect(() => {
    const viewport = window.visualViewport;
    const update = () =>
      setStyle({
        top: `calc(var(--safe-top) + ${viewport?.offsetTop ?? 0}px)`,
        height: `calc(${viewport?.height ?? window.innerHeight}px - var(--safe-top))`,
        bottom: "auto",
      });
    update();
    viewport?.addEventListener("resize", update);
    viewport?.addEventListener("scroll", update);
    window.addEventListener("resize", update);
    return () => {
      viewport?.removeEventListener("resize", update);
      viewport?.removeEventListener("scroll", update);
      window.removeEventListener("resize", update);
    };
  }, []);
  return style;
}
