/**
 * 每日时长选择卡 — 复用自由输入的 TimeOptionCard 与 TIME_OPTIONS。
 */

import type { FC } from "react";

import TimeOptionCard from "@/components/plan/TimeOptionCard";
import { TIME_OPTIONS } from "@/constants/timeOptions";
import type { GuidedDraft } from "@/types/guidedOutline";

interface Props {
  draft: GuidedDraft;
  onPick: (minutes: number) => Promise<void>;
  busy: boolean;
}

const TimePickCard: FC<Props> = ({ draft, onPick, busy }) => {
  const chosen = draft.daily_minutes;
  return (
    <div className="go-card go-time-pick">
      <div className="go-card-caption">每天学多久?</div>
      <div className="time-options-grid">
        {TIME_OPTIONS.map((opt) => (
          <TimeOptionCard
            key={opt.minutes}
            minutes={opt.minutes}
            label={opt.label}
            selected={chosen === opt.minutes}
            onSelect={() => {
              if (!busy) void onPick(opt.minutes);
            }}
          />
        ))}
      </div>
      {chosen !== null && <div className="go-card-done-hint">已选择每天 {chosen} 分钟</div>}
    </div>
  );
};

export default TimePickCard;
