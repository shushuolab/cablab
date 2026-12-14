import { useId, useState } from "react";
import PressButton from "@/components/ui/PressButton";

export default function QuestionCountCard({
  recommended,
  maximum,
  disabled,
  onPick,
}: {
  draftId: string;
  revision: number;
  recommended: number;
  maximum: number;
  disabled: boolean;
  onPick: (count: number) => Promise<void>;
}) {
  const helpId = useId();
  const [count, setCount] = useState(String(recommended));
  const valid = /^\d+$/.test(count) && Number(count) >= 1 && Number(count) <= maximum;
  return (
    <form
      className="go-card go-question-count-card"
      onSubmit={(event) => {
        event.preventDefault();
        if (!disabled && valid) void onPick(Number(count));
      }}
    >
      <div className="go-count-heading">
        <div className="go-card-caption">首次题量</div>
        <span>推荐 {recommended} 题</span>
      </div>
      <div className="go-count-picker">
        <PressButton
          className="go-count-step"
          aria-label="减少题数"
          disabled={disabled || !valid || Number(count) <= 1}
          onClick={() => setCount(String(Number(count) - 1))}
        >
          <span aria-hidden="true">−</span>
        </PressButton>
        <label className="go-count-value">
          <input
            aria-label="首次题量"
            aria-describedby={helpId}
            aria-invalid={!valid}
            inputMode="numeric"
            enterKeyHint="done"
            value={count}
            onChange={(event) => setCount(event.target.value)}
            onFocus={(event) => event.currentTarget.select()}
            disabled={disabled}
          />
          <span>题</span>
        </label>
        <PressButton
          className="go-count-step"
          aria-label="增加题数"
          disabled={disabled || !valid || Number(count) >= maximum}
          onClick={() => setCount(String(Number(count) + 1))}
        >
          <span aria-hidden="true">+</span>
        </PressButton>
      </div>
      <p className="go-count-help" id={helpId}>
        可选 1–{maximum} 题，后续按学习情况调整。
      </p>
      <PressButton type="submit" className="btn-primary" disabled={disabled || !valid}>
        确认题量
      </PressButton>
    </form>
  );
}
