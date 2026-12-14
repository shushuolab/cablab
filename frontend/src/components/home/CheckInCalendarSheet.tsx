import { useEffect, useState } from "react";
import type { CheckInCalendar } from "@/types/stats";
import {
  calendarToday,
  checkInMonth,
  loadCheckInCalendar,
  readCheckInCache,
} from "@/utils/checkInCalendar";
import BottomSheet from "@/components/ui/BottomSheet";
import PressButton from "@/components/ui/PressButton";
import UIIcon from "@/components/ui/UIIcon";
import "@/styles/check-in-calendar.css";

export default function CheckInCalendarSheet({
  scope,
  onClose,
}: {
  scope: string;
  onClose: () => void;
}) {
  const [data, setData] = useState<CheckInCalendar | null>(() => readCheckInCache(scope));
  const [error, setError] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let active = true;
    void loadCheckInCalendar(scope).then(
      (fresh) => {
        if (active) {
          setData(fresh);
          setError(false);
        }
      },
      () => {
        if (active) setError(true);
      },
    );
    return () => {
      active = false;
    };
  }, [scope, attempt]);

  useEffect(() => {
    if (!data) return;
    const timer = window.setInterval(() => {
      if (calendarToday(data.timezone) !== data.today) {
        setData(null);
        setError(false);
        setAttempt((value) => value + 1);
      }
    }, 30_000);
    return () => window.clearInterval(timer);
  }, [data]);

  return (
    <BottomSheet title="打卡日历" className="check-in-sheet" onClose={onClose}>
      {data ? (
        <Calendar key={data.today} data={data} />
      ) : (
        <div className="check-in-status" role="status">
          {error ? "打卡记录加载失败" : "正在加载打卡记录…"}
        </div>
      )}
      {error && (
        <div className="check-in-error" role="status">
          {data && <span>刷新失败，当前显示已缓存记录</span>}
          <PressButton
            className="ui-text-button"
            onClick={() => {
              setError(false);
              setAttempt((value) => value + 1);
            }}
          >
            重试
          </PressButton>
        </div>
      )}
    </BottomSheet>
  );
}

function Calendar({ data }: { data: CheckInCalendar }) {
  const [offset, setOffset] = useState(0);
  const month = checkInMonth(data.today, offset);
  const checked = new Set(data.checked_dates);
  return (
    <>
      <p className="check-in-streak">
        连续打卡 <strong>{data.current_streak}</strong> 天
      </p>
      <div className="check-in-navigation">
        <PressButton
          className="check-in-arrow"
          aria-label="上个月"
          disabled={offset <= -2}
          onClick={() => setOffset((value) => Math.max(-2, value - 1))}
        >
          <UIIcon name="back" />
        </PressButton>
        <h3 aria-live="polite" aria-atomic="true">
          {month.label}
        </h3>
        <PressButton
          className="check-in-arrow"
          aria-label="下个月"
          disabled={offset >= 0}
          onClick={() => setOffset((value) => Math.min(0, value + 1))}
        >
          <UIIcon name="next" />
        </PressButton>
      </div>
      <div className="check-in-weekdays" aria-hidden="true">
        {["一", "二", "三", "四", "五", "六", "日"].map((day) => (
          <span key={day}>{day}</span>
        ))}
      </div>
      <ol className="check-in-days" aria-label={`${month.label}打卡记录`}>
        {month.cells.map((cell, index) => {
          if (!cell) return <li key={index} aria-hidden="true" />;
          const isChecked = checked.has(cell.date);
          const isToday = cell.date === data.today;
          const future = cell.date > data.today;
          return (
            <li
              key={index}
              data-date={cell.date}
              className={`${isChecked ? "is-checked " : ""}${future ? "is-future" : ""}`}
              aria-current={isToday ? "date" : undefined}
              aria-label={`${cell.date}${isToday ? "，今天" : ""}，${isChecked ? "已打卡" : future ? "未到日期" : "未打卡"}`}
            >
              <span>{cell.day}</span>
            </li>
          );
        })}
      </ol>
      <div className="check-in-legend">
        <span>
          <i className="is-checked" aria-hidden="true" />
          已打卡
        </span>
        <span>
          <i className="is-today" aria-hidden="true" />
          今天
        </span>
      </div>
    </>
  );
}
