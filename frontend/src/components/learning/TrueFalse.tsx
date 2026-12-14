import type { FC } from "react";
import type { ChoiceReveal } from "@/components/learning/SingleChoice";

interface Props {
  selected: string | null;
  onSelect: (value: "true" | "false") => void;
  disabled: boolean;
  /** grading in flight: the picked card heartbeats, the other dims away */
  pending?: boolean;
  /** verdict landed: green ring on the right answer, red shake on a miss */
  reveal?: ChoiceReveal | null;
}

const CARDS: { value: "true" | "false"; label: string; icon: "check" | "cross" }[] = [
  { value: "true", label: "正确", icon: "check" },
  { value: "false", label: "错误", icon: "cross" },
];

function CardIcon({ icon }: { icon: "check" | "cross" }) {
  return icon === "check" ? (
    <svg
      viewBox="0 0 24 24"
      width="26"
      height="26"
      fill="none"
      stroke="currentColor"
      strokeWidth="3"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <polyline points="20 6 9 17 4 12" />
    </svg>
  ) : (
    <svg
      viewBox="0 0 24 24"
      width="24"
      height="24"
      fill="none"
      stroke="currentColor"
      strokeWidth="3"
      strokeLinecap="round"
      aria-hidden="true"
    >
      <line x1="18" y1="6" x2="6" y2="18" />
      <line x1="6" y1="6" x2="18" y2="18" />
    </svg>
  );
}

/**
 * True/false (判断题) answer pad — two large side-by-side cards
 * (✓ 正确 / ✗ 错误), the 驾考宝典-style layout. Mirrors SingleChoice's
 * state machine exactly so the parent wiring is symmetrical:
 *
 *   default   tinted icon circle + soft card
 *   selected  primary border/tint, spring pop
 *   pending   picked card heartbeats while the submit request is in flight
 *   reveal    picked → green/red; the right answer gets a green pulse ring;
 *             the other card dims. Give-ups (selected empty) simply reveal
 *             the right answer.
 *
 * Values are the canonical backend strings "true" / "false"; reveal
 * comparison is case-insensitive. Entrance: cards cascade in (40ms stagger)
 * on remount — LearningSession keys the question card by question_id.
 */
const TrueFalse: FC<Props> = ({ selected, onSelect, disabled, pending = false, reveal = null }) => {
  const revealAnswer = reveal?.standardAnswer.trim().toLowerCase() ?? null;

  return (
    <div className={`truefalse-options${reveal ? " revealing" : ""}`}>
      {CARDS.map((card, i) => {
        const isPicked = selected === card.value;
        const isRevealPicked = reveal?.selected === card.value;
        const isStandard = revealAnswer === card.value;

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
            key={card.value}
            type="button"
            className={`truefalse-card${state}`}
            style={{ animationDelay: pending || reveal ? undefined : `${0.1 + i * 0.04}s` }}
            disabled={disabled}
            onClick={() => onSelect(card.value)}
          >
            <span className="truefalse-icon" aria-hidden="true">
              <CardIcon icon={card.icon} />
            </span>
            <span className="truefalse-label">{card.label}</span>
          </button>
        );
      })}
    </div>
  );
};

export default TrueFalse;
