import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { usePressFeedback } from "@/hooks/usePressFeedback";

const ROW_HEIGHT = 44;

function WheelOption({
  id,
  value,
  selected,
  onSelect,
}: {
  id: string;
  value: string;
  selected: boolean;
  onSelect: () => void;
}) {
  const press = usePressFeedback();
  return (
    <button
      type="button"
      role="option"
      id={id}
      className="ui-wheel-option"
      tabIndex={-1}
      aria-selected={selected}
      data-value={value}
      {...press.props}
      onClick={(event) => {
        if (!press.shouldCancel(event)) onSelect();
      }}
    >
      {value}
    </button>
  );
}

/** Touch scrolling, tap selection and keyboard navigation share one snapped value. */
export default function NumberWheel({
  label,
  unit,
  count,
  value,
  onChange,
  onScrollingChange,
}: {
  label: string;
  unit: string;
  count: number;
  value: string;
  onChange: (value: string) => void;
  onScrollingChange: (scrolling: boolean) => void;
}) {
  const id = useId();
  const viewport = useRef<HTMLDivElement>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [scrolling, setScrolling] = useState(false);
  const values = Array.from({ length: count }, (_, i) => String(i).padStart(2, "0"));
  useLayoutEffect(() => {
    if (viewport.current) viewport.current.scrollTop = Number(value) * ROW_HEIGHT;
  }, [value]);
  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );
  const select = (next: number) => {
    const index = Math.max(0, Math.min(count - 1, next));
    onChange(String(index).padStart(2, "0"));
    viewport.current?.scrollTo({ top: index * ROW_HEIGHT, behavior: "instant" });
  };
  return (
    <div className="ui-number-field">
      <span id={`${id}-label`} className="ui-number-label">
        {label}
      </span>
      <div className="ui-wheel-frame">
        <div className="ui-wheel-selection" aria-hidden="true" />
        <div
          ref={viewport}
          className="ui-number-wheel"
          role="listbox"
          tabIndex={0}
          aria-labelledby={`${id}-label`}
          aria-activedescendant={`${id}-${value}`}
          data-unit={unit}
          data-scrolling={scrolling}
          onKeyDown={(event) => {
            const deltas: Record<string, number> = {
              ArrowUp: -1,
              ArrowDown: 1,
              PageUp: -5,
              PageDown: 5,
            };
            if (event.key in deltas) {
              event.preventDefault();
              select(Number(value) + deltas[event.key]!);
            } else if (event.key === "Home" || event.key === "End") {
              event.preventDefault();
              select(event.key === "Home" ? 0 : count - 1);
            }
          }}
          onScroll={() => {
            setScrolling(true);
            onScrollingChange(true);
            if (timer.current) clearTimeout(timer.current);
            timer.current = setTimeout(() => {
              const index = Math.max(
                0,
                Math.min(count - 1, Math.round((viewport.current?.scrollTop ?? 0) / ROW_HEIGHT)),
              );
              onChange(String(index).padStart(2, "0"));
              if (viewport.current) viewport.current.scrollTop = index * ROW_HEIGHT;
              setScrolling(false);
              onScrollingChange(false);
            }, 140);
          }}
        >
          {values.map((item) => (
            <WheelOption
              key={item}
              id={`${id}-${item}`}
              value={item}
              selected={item === value}
              onSelect={() => select(Number(item))}
            />
          ))}
        </div>
      </div>
    </div>
  );
}
