import { useState } from "react";
import DateRangePicker from "@/components/ui/DateRangePicker";
import type { DateRange } from "@/components/ui/DateRangePicker";
export type { DateRange } from "@/components/ui/DateRangePicker";
import PressButton from "@/components/ui/PressButton";
import UIIcon from "@/components/ui/UIIcon";
import type { FC } from "react";

interface Props {
  value: DateRange | null;
  onChange: (range: DateRange | null) => void;
}

function formatDate(d: Date): string {
  const year = d.getFullYear();
  const month = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

function getToday(): string {
  return formatDate(new Date());
}

function getYesterday(): string {
  const d = new Date();
  d.setDate(d.getDate() - 1);
  return formatDate(d);
}

function getWeekStart(): string {
  const d = new Date();
  const day = d.getDay();
  const diff = d.getDate() - day + (day === 0 ? -6 : 1);
  d.setDate(diff);
  return formatDate(d);
}

function getWeekEnd(): string {
  const d = new Date();
  const day = d.getDay();
  const diff = d.getDate() - day + (day === 0 ? 0 : 7);
  d.setDate(diff);
  return formatDate(d);
}

function getLastWeekStart(): string {
  const d = new Date();
  const day = d.getDay();
  const diff = d.getDate() - day + (day === 0 ? -13 : -6);
  d.setDate(diff);
  return formatDate(d);
}

function getLastWeekEnd(): string {
  const d = new Date();
  const day = d.getDay();
  const diff = d.getDate() - day + (day === 0 ? -7 : 0);
  d.setDate(diff);
  return formatDate(d);
}

function getMonthStart(): string {
  const d = new Date();
  d.setDate(1);
  return formatDate(d);
}

function getMonthEnd(): string {
  const d = new Date();
  d.setMonth(d.getMonth() + 1, 0);
  return formatDate(d);
}

function getLastMonthStart(): string {
  const d = new Date();
  d.setMonth(d.getMonth() - 1, 1);
  return formatDate(d);
}

function getLastMonthEnd(): string {
  const d = new Date();
  d.setDate(0);
  return formatDate(d);
}

function getDaysAgo(n: number): string {
  const d = new Date();
  d.setDate(d.getDate() - n);
  return formatDate(d);
}

const PRESETS: { label: string; getRange: () => DateRange }[] = [
  { label: "今天", getRange: () => ({ date_from: getToday(), date_to: getToday() }) },
  { label: "昨天", getRange: () => ({ date_from: getYesterday(), date_to: getYesterday() }) },
  { label: "本周", getRange: () => ({ date_from: getWeekStart(), date_to: getWeekEnd() }) },
  { label: "上周", getRange: () => ({ date_from: getLastWeekStart(), date_to: getLastWeekEnd() }) },
  { label: "本月", getRange: () => ({ date_from: getMonthStart(), date_to: getMonthEnd() }) },
  {
    label: "上月",
    getRange: () => ({ date_from: getLastMonthStart(), date_to: getLastMonthEnd() }),
  },
  { label: "最近7天", getRange: () => ({ date_from: getDaysAgo(6), date_to: getToday() }) },
  { label: "最近30天", getRange: () => ({ date_from: getDaysAgo(29), date_to: getToday() }) },
];

const DateFilter: FC<Props> = ({ value, onChange }) => {
  const [expanded, setExpanded] = useState(false);
  const label = value
    ? value.date_from === value.date_to
      ? value.date_from
      : `${value.date_from} 至 ${value.date_to}`
    : "全部日期";
  function apply(range: DateRange | null) {
    onChange(range);
    setExpanded(false);
  }
  return (
    <>
      <PressButton
        className={`history-date-trigger${value ? " is-active" : ""}`}
        aria-haspopup="dialog"
        onClick={() => setExpanded(true)}
      >
        <UIIcon name="calendar" width="17" height="17" />
        <span>{label}</span>
        <UIIcon name="next" width="14" height="14" />
      </PressButton>
      {expanded && (
        <DateRangePicker
          title="筛选日期"
          value={value}
          onClose={() => setExpanded(false)}
          onConfirm={apply}
          presets={[
            { label: "全部日期", value: null },
            ...PRESETS.map((preset) => ({ label: preset.label, value: preset.getRange() })),
          ]}
        />
      )}
    </>
  );
};

export default DateFilter;
