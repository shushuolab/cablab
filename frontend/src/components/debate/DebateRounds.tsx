import PressButton from "@/components/ui/PressButton";
import UIIcon from "@/components/ui/UIIcon";
import { DEBATE_ROUNDS, type DebateRoundCount } from "@/services/debate";

export default function DebateRounds({
  value,
  onChange,
  disabled = false,
}: {
  value: DebateRoundCount;
  onChange: (value: DebateRoundCount) => void;
  disabled?: boolean;
}) {
  return (
    <section className="debate-rounds" aria-label="辩论轮数">
      <h2>辩论轮数</h2>
      <div className="debate-round-options" role="group" aria-label="选择辩论轮数">
        {DEBATE_ROUNDS.map((rounds) => (
          <PressButton
            key={rounds}
            aria-pressed={value === rounds}
            disabled={disabled}
            onClick={() => {
              if (value !== rounds) onChange(rounds);
            }}
          >
            {rounds} 轮{value === rounds && <UIIcon name="check" width="16" height="16" />}
          </PressButton>
        ))}
      </div>
      <p>每轮双方各发言一次</p>
    </section>
  );
}
