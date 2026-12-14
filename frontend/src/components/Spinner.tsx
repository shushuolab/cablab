import type { FC } from "react";

export type SpinnerSize = "md" | "sm" | "xs";

interface SpinnerProps {
  /** md = 36px (default), sm = 18px, xs = 14px */
  size?: SpinnerSize;
}

/**
 * The app-wide loading ring. Single source of truth for the spinning-circle
 * animation — styles live in common.css ("Loading primitives" section).
 * Spacing around the spinner is the parent container's job (use flex gap).
 */
const Spinner: FC<SpinnerProps> = ({ size = "md" }) => (
  <div className={size === "md" ? "spinner" : `spinner spinner-${size}`} aria-hidden="true" />
);

export default Spinner;
