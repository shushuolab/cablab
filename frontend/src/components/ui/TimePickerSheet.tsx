import { useEffect, useRef, useState } from "react";
import BottomSheet from "./BottomSheet";
import NumberWheel from "./NumberWheel";

/** A reusable 24-hour picker; optional dates make it a one-off appointment picker. */
export default function TimePickerSheet({
  title = "选择时间",
  time,
  date,
  dates,
  minimumLeadMinutes = 0,
  maximum,
  onConfirm,
  onClose,
  className = "",
  hint = "选择合适的时间",
  invalidMessage = "请选择有效的日期和时间",
}: {
  title?: string;
  time: string;
  date?: string;
  dates?: { value: string; label: string }[];
  minimumLeadMinutes?: number;
  maximum?: Date;
  onConfirm: (time: string, date?: string) => void;
  onClose: () => void;
  className?: string;
  hint?: string;
  invalidMessage?: string;
}) {
  const [hour, setHour] = useState(time.split(":")[0] ?? "08");
  const [minute, setMinute] = useState(time.split(":")[1] ?? "00");
  const [hourScrolling, setHourScrolling] = useState(false);
  const [minuteScrolling, setMinuteScrolling] = useState(false);
  const value = `${hour}:${minute}`;
  const [day, setDay] = useState(date ?? dates?.[0]?.value ?? "");
  const [now, setWallNow] = useState(Date.now);
  const datesRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const area = datesRef.current;
    const selected = area?.querySelector<HTMLElement>('[aria-pressed="true"]');
    if (area && selected)
      area.scrollLeft +=
        selected.getBoundingClientRect().left -
        area.getBoundingClientRect().left -
        (area.clientWidth - selected.clientWidth) / 2;
  }, [day]);
  useEffect(() => {
    const timer = setInterval(() => setWallNow(Date.now()), 15000);
    return () => clearInterval(timer);
  }, []);
  const selected = day ? new Date(`${day}T${value}:00`).getTime() : null;
  const valid =
    /^([01]\d|2[0-3]):[0-5]\d$/.test(value) &&
    (!dates ||
      (selected !== null &&
        selected >= now + minimumLeadMinutes * 60000 &&
        (!maximum || selected <= maximum.getTime())));
  return (
    <BottomSheet
      title={title}
      onClose={onClose}
      className={`ui-time-picker ${className}`}
      footer={
        <button
          type="button"
          className="ui-form-primary"
          disabled={!valid || hourScrolling || minuteScrolling}
          onClick={() => {
            if (hourScrolling || minuteScrolling) return;
            if (
              dates &&
              (selected === null || selected < Date.now() + minimumLeadMinutes * 60000)
            ) {
              setWallNow(Date.now());
              return;
            }
            onConfirm(value, day || undefined);
          }}
        >
          确认时间
        </button>
      }
    >
      {dates && (
        <>
          <p className="ui-form-note">至少提前 {minimumLeadMinutes} 分钟预约</p>
          <div ref={datesRef} className="ui-time-dates" role="group" aria-label="收听日期">
            {dates.map((item) => (
              <button
                key={item.value}
                type="button"
                aria-pressed={day === item.value}
                onClick={() => setDay(item.value)}
              >
                {item.label}
              </button>
            ))}
          </div>
        </>
      )}
      <div className="ui-time-columns">
        <NumberWheel
          label="时"
          unit="hour"
          count={24}
          value={hour}
          onChange={setHour}
          onScrollingChange={setHourScrolling}
        />
        <span className="ui-time-colon" aria-hidden="true">
          :
        </span>
        <NumberWheel
          label="分"
          unit="minute"
          count={60}
          value={minute}
          onChange={setMinute}
          onScrollingChange={setMinuteScrolling}
        />
      </div>
      <p className="ui-form-note ui-time-hint" role="status">
        {!valid
          ? invalidMessage
          : dates
            ? `${dates.find((item) => item.value === day)?.label ?? day} ${value}`
            : hint}
      </p>
    </BottomSheet>
  );
}
