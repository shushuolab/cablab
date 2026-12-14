import PressButton from "@/components/ui/PressButton";
import type { DepthOption } from "@/types/outline";

interface Props {
  option: DepthOption;
  selected: boolean;
  onSelect: () => void;
  disabled?: boolean;
}

export default function DepthOptionCard({ option, selected, onSelect, disabled }: Props) {
  return (
    <PressButton
      disabled={disabled}
      className={`depth-option-card${selected ? " selected" : ""}`}
      onClick={onSelect}
    >
      <div className="depth-option-label">{option.label}</div>
      <div className="depth-option-desc">{option.description}</div>
      <div className="depth-option-duration">{option.estimated_duration}</div>
    </PressButton>
  );
}
