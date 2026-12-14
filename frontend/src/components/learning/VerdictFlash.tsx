import type { FC } from "react";

interface Props {
  correct: boolean;
  /** called when the wash animation finishes so the parent can unmount it */
  onDone: () => void;
}

/**
 * Full-screen verdict wash: a green/red light rises from the bottom of the
 * screen the instant a grading result lands, then fades out (~600ms) and
 * self-destructs via onAnimationEnd. `pointer-events: none` — it never eats
 * a tap, the result sheet underneath stays immediately interactive.
 *
 * Paired with haptics (success/error notification) in LearningSession; the
 * pair is the emotional peak of the question loop.
 */
const VerdictFlash: FC<Props> = ({ correct, onDone }) => (
  <div
    className={`verdict-flash ${correct ? "correct" : "incorrect"}`}
    onAnimationEnd={onDone}
    aria-hidden="true"
  />
);

export default VerdictFlash;
