import { useRef, useState, type MouseEvent, type PointerEvent } from "react";

/** WebView 中即时反馈，移动/滚动取消后不留下按下状态或触发点击。 */
export function usePressFeedback<T extends HTMLElement = HTMLButtonElement>() {
  const [pressed, setPressed] = useState(false);
  const [pointerFocus, setPointerFocus] = useState(false);
  const start = useRef<{ x: number; y: number } | null>(null);
  const cancelled = useRef(false);
  const clear = () => {
    start.current = null;
    setPressed(false);
  };
  return {
    props: {
      "data-pressed": pressed,
      "data-pointer-focus": pointerFocus,
      onKeyDown: () => setPointerFocus(false),
      onPointerDown: (event: PointerEvent<T>) => {
        start.current = { x: event.clientX, y: event.clientY };
        cancelled.current = false;
        setPressed(true);
        setPointerFocus(true);
      },
      onPointerMove: (event: PointerEvent<T>) => {
        const origin = start.current;
        if (origin && Math.hypot(event.clientX - origin.x, event.clientY - origin.y) > 8) {
          cancelled.current = true;
          clear();
        }
      },
      onPointerUp: clear,
      onLostPointerCapture: clear,
      onBlur: () => {
        clear();
        setPointerFocus(false);
      },
      onPointerCancel: () => {
        cancelled.current = true;
        clear();
      },
      onPointerLeave: () => {
        if (start.current) cancelled.current = true;
        clear();
      },
    },
    shouldCancel: (event: MouseEvent<T>) => cancelled.current && event.detail !== 0,
  };
}
