import { useState } from "react";
import "@/styles/date-range-picker.css";
import BottomSheet from "./BottomSheet";
import PressButton from "./PressButton";
import UIIcon from "./UIIcon";

/** Local calendar dates, inclusive at both ends. No UTC conversion. */
export interface DateRange {
  date_from: string;
  date_to: string;
}

export interface DateRangePreset {
  label: string;
  value: DateRange | null;
}

function localDate(year: number, month: number, day = 1) {
  const date = new Date(0);
  date.setHours(12, 0, 0, 0);
  date.setFullYear(year, month, day);
  return date;
}

function dateKey(date: Date) {
  return `${String(date.getFullYear()).padStart(4, "0")}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

/**
 * Shared mobile date-range picker. Mount when opened to reset its draft from value.
 * Calendar changes stay local until confirmed; shortcuts confirm immediately.
 * Use this component for mobile date-range selection instead of native date inputs.
 */
export default function DateRangePicker({
  value,
  onConfirm,
  onClose,
  presets = [],
  title = "选择日期",
}: {
  value: DateRange | null;
  onConfirm: (range: DateRange | null) => void;
  onClose: () => void;
  presets?: DateRangePreset[];
  title?: string;
}) {
  const [start, setStart] = useState(value?.date_from ?? "");
  const [end, setEnd] = useState(value?.date_to ?? "");
  const [picking, setPicking] = useState<"start" | "end">("start");
  const [month, setMonth] = useState(() => {
    if (value?.date_from) {
      const [year, month] = value.date_from.split("-").map(Number);
      return localDate(year!, month! - 1);
    }
    const now = new Date();
    return localDate(now.getFullYear(), now.getMonth());
  });
  const [choosingMonth, setChoosingMonth] = useState(false);
  const year = month.getFullYear();
  const monthIndex = month.getMonth();
  const today = dateKey(new Date());
  const firstWeekday = (month.getDay() + 6) % 7;
  const daysInMonth = localDate(year, monthIndex + 1, 0).getDate();
  const valid = !!start && !!end && start <= end;

  function selectDate(date: string) {
    if (picking === "start" || !start) {
      setStart(date);
      setEnd("");
      setPicking("end");
    } else {
      setStart(date < start ? date : start);
      setEnd(date < start ? start : date);
      setPicking("start");
    }
  }

  function moveMonth(delta: number) {
    setMonth(localDate(year, monthIndex + delta));
  }

  return (
    <BottomSheet
      title={title}
      onClose={onClose}
      className="ui-date-picker"
      footer={
        <PressButton
          className="btn-primary ui-date-confirm"
          disabled={!valid}
          onClick={() => onConfirm({ date_from: start, date_to: end })}
        >
          确定
        </PressButton>
      }
    >
      {presets.length > 0 && (
        <div className="ui-date-presets" aria-label="快捷日期">
          {presets.map((preset) => (
            <PressButton
              key={preset.label}
              aria-pressed={
                preset.value
                  ? preset.value.date_from === start && preset.value.date_to === end
                  : !start && !end
              }
              onClick={() => onConfirm(preset.value)}
            >
              {preset.label}
            </PressButton>
          ))}
        </div>
      )}
      <div className="ui-date-range-fields" aria-label="日期范围">
        <PressButton aria-pressed={picking === "start"} onClick={() => setPicking("start")}>
          <small>开始日期</small>
          <strong>{start || "请选择"}</strong>
        </PressButton>
        <span aria-hidden="true">至</span>
        <PressButton
          aria-pressed={picking === "end"}
          onClick={() => setPicking(start ? "end" : "start")}
        >
          <small>结束日期</small>
          <strong>{end || "请选择"}</strong>
        </PressButton>
      </div>
      <div className="ui-date-calendar">
        <div className="ui-date-navigation">
          <PressButton
            className="ui-date-arrow"
            aria-label={choosingMonth ? "上一年" : "上个月"}
            disabled={year <= 1 && (choosingMonth || monthIndex === 0)}
            onClick={() =>
              choosingMonth ? setMonth(localDate(year - 1, monthIndex)) : moveMonth(-1)
            }
          >
            <UIIcon name="back" />
          </PressButton>
          <PressButton
            className="ui-date-heading"
            aria-label={choosingMonth ? "返回日期选择" : "选择年月"}
            aria-expanded={choosingMonth}
            onClick={() => setChoosingMonth(!choosingMonth)}
          >
            {year}年{!choosingMonth && `${monthIndex + 1}月`}
            <UIIcon name="next" width="15" height="15" />
          </PressButton>
          <PressButton
            className="ui-date-arrow"
            aria-label={choosingMonth ? "下一年" : "下个月"}
            disabled={year >= 9999 && (choosingMonth || monthIndex === 11)}
            onClick={() =>
              choosingMonth ? setMonth(localDate(year + 1, monthIndex)) : moveMonth(1)
            }
          >
            <UIIcon name="next" />
          </PressButton>
        </div>
        {choosingMonth ? (
          <div className="ui-date-months" aria-label={`${year}年月份`}>
            {Array.from({ length: 12 }, (_, index) => (
              <PressButton
                key={index}
                aria-pressed={index === monthIndex}
                onClick={() => {
                  setMonth(localDate(year, index));
                  setChoosingMonth(false);
                }}
              >
                {index + 1}月
              </PressButton>
            ))}
          </div>
        ) : (
          <>
            <div className="ui-date-weekdays" aria-hidden="true">
              {["一", "二", "三", "四", "五", "六", "日"].map((day) => (
                <span key={day}>{day}</span>
              ))}
            </div>
            <div className="ui-date-days" aria-label={`${year}年${monthIndex + 1}月`}>
              {Array.from(
                { length: Math.ceil((firstWeekday + daysInMonth) / 7) * 7 },
                (_, index) => {
                  const day = index - firstWeekday + 1;
                  if (day < 1 || day > daysInMonth) return <span key={index} />;
                  const date = dateKey(localDate(year, monthIndex, day));
                  const isStart = date === start;
                  const isEnd = date === end;
                  const between = !!start && !!end && date > start && date < end;
                  return (
                    <PressButton
                      key={index}
                      className={`ui-date-day${isStart ? " is-start" : ""}${isEnd ? " is-end" : ""}${between ? " is-between" : ""}${isStart && !end ? " is-single" : ""}`}
                      data-date={date}
                      aria-label={`${year}年${monthIndex + 1}月${day}日${isStart ? "，开始日期" : ""}${isEnd ? "，结束日期" : ""}`}
                      aria-pressed={isStart || isEnd || between}
                      aria-current={date === today ? "date" : undefined}
                      onClick={() => selectDate(date)}
                    >
                      <span>{day}</span>
                    </PressButton>
                  );
                },
              )}
            </div>
          </>
        )}
      </div>
      <p className="ui-date-hint" role="status">
        {valid
          ? `已选 ${start} 至 ${end}`
          : picking === "end"
            ? "请选择结束日期，可再次点击同一天"
            : "请选择开始日期"}
      </p>
    </BottomSheet>
  );
}
