import type { FC } from "react";
import type { ChoiceOption } from "@/types/session";
import MarkdownText from "@/components/MarkdownText";

/** Post-grading reveal data: whose pick was it, and was it right. */
export interface ChoiceReveal {
  /** the user's submitted label; empty string for "不知道" give-ups */
  selected: string | null;
  standardAnswer: string;
  isCorrect: boolean;
}

interface Props {
  options: ChoiceOption[];
  selected: string | null;
  onSelect: (label: string) => void;
  disabled: boolean;
  /** grading in flight: the picked tile heartbeats, the rest dim away */
  pending?: boolean;
  /** verdict landed: ✓/✗ badges, green ring on the right answer, one soft shake on a miss */
  reveal?: ChoiceReveal | null;
}

/**
 * Single-choice option list, rendered as soft "tiles" (surface bg, no
 * borders) with a circular letter badge — the badge is the state carrier:
 *
 *   default   tinted circle + primary letter
 *   selected  solid primary circle, white letter (spring pop)
 *   pending   selected tile heartbeats while the submit request is in flight
 *   reveal    selected → green ✓ / red ✗; the right answer gets a green
 *             pulse ring; everything else dims. Give-ups (selected empty)
 *             simply reveal the right answer.
 *
 * Entrance choreography: tiles cascade in (40ms stagger) whenever the
 * component remounts — LearningSession keys it by question_id, so every new
 * question re-deals the options.
 */
const SingleChoice: FC<Props> = ({
  options,
  selected,
  onSelect,
  disabled,
  pending = false,
  reveal = null,
}) => {
  return (
    <div className={`choice-options${reveal ? " revealing" : ""}`}>
      {options.map((opt, i) => {
        const isPicked = selected === opt.label;
        const isRevealPicked = reveal?.selected === opt.label;
        const isStandard = reveal?.standardAnswer === opt.label;

        let state = "";
        if (reveal) {
          if (isRevealPicked && reveal.isCorrect) state = " reveal-correct";
          else if (isRevealPicked && !reveal.isCorrect) state = " reveal-wrong";
          else if (isStandard) state = " reveal-answer";
          else state = " reveal-dim";
        } else if (pending) {
          state = isPicked ? " pending-picked" : " pending-dim";
        } else if (isPicked) {
          state = " selected";
        }

        return (
          <button
            key={opt.label}
            type="button"
            className={`choice-option${state}`}
            style={{ animationDelay: pending || reveal ? undefined : `${0.1 + i * 0.04}s` }}
            disabled={disabled}
            onClick={() => onSelect(opt.label)}
          >
            <span className="choice-badge" aria-hidden="true">
              {reveal && (isRevealPicked || isStandard) ? (
                isRevealPicked && !reveal.isCorrect ? (
                  <svg
                    className="badge-mark"
                    viewBox="0 0 24 24"
                    width="14"
                    height="14"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="3.2"
                    strokeLinecap="round"
                  >
                    <line x1="18" y1="6" x2="6" y2="18" />
                    <line x1="6" y1="6" x2="18" y2="18" />
                  </svg>
                ) : (
                  <svg
                    className="badge-mark"
                    viewBox="0 0 24 24"
                    width="15"
                    height="15"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="3.2"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  >
                    <polyline points="20 6 9 17 4 12" />
                  </svg>
                )
              ) : (
                opt.label
              )}
            </span>
            <span className="choice-text">
              <MarkdownText content={opt.text} className="md-inline" />
            </span>
          </button>
        );
      })}
    </div>
  );
};

export default SingleChoice;
