import { useState, type ComponentProps } from "react";

/** Text entry keeps a primary border on touch and a visible outline for keyboard navigation. */
export default function DebateTextarea({
  onPointerDown,
  onBlur,
  onKeyDown,
  ...props
}: ComponentProps<"textarea">) {
  const [pointerFocus, setPointerFocus] = useState(false);
  return (
    <textarea
      {...props}
      data-pointer-focus={pointerFocus}
      onPointerDown={(event) => {
        setPointerFocus(true);
        onPointerDown?.(event);
      }}
      onBlur={(event) => {
        setPointerFocus(false);
        onBlur?.(event);
      }}
      onKeyDown={(event) => {
        if (event.key === "Tab") setPointerFocus(false);
        onKeyDown?.(event);
      }}
    />
  );
}
