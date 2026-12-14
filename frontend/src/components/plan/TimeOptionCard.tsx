import type { FC } from "react";

interface Props {
  minutes: number;
  label: string;
  selected: boolean;
  onSelect: () => void;
}

const TimeOptionCard: FC<Props> = ({ minutes, label, selected, onSelect }) => (
  <button
    type="button"
    className={`time-option-card${selected ? " selected" : ""}`}
    onClick={onSelect}
  >
    <div className="time-option-value">{minutes}</div>
    <div className="time-option-unit">分钟/天</div>
    <div className="time-option-label">{label}</div>
  </button>
);

export default TimeOptionCard;
