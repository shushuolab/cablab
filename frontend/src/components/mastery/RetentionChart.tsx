/**
 * RetentionChart — 8-week retention area chart for the mastery tab.
 *
 * Draws itself (stroke dash + area fade) once `animate` flips true.
 * Pure SVG, no chart library (matches the rest of the app).
 */

import { useMemo } from "react";
import type { FC } from "react";

import type { RetentionPoint } from "@/types/mastery";
import { smoothPath, type Pt } from "@/utils/svgPath";

const W = 320;
const H = 118;
const PAD_L = 8;
const PAD_R = 14;
const PAD_T = 14;
const PAD_B = 8;
/** Fixed domain so week-to-week shape is comparable and honest. */
const V_MIN = 0;
const V_MAX = 100;

interface Props {
  points: RetentionPoint[];
  animate: boolean;
}

const RetentionChart: FC<Props> = ({ points, animate }) => {
  const { line, area, dots, last } = useMemo(() => {
    const n = points.length;
    const x = (i: number) => PAD_L + (i / Math.max(1, n - 1)) * (W - PAD_L - PAD_R);
    const y = (v: number) =>
      PAD_T +
      (1 - (Math.min(V_MAX, Math.max(V_MIN, v)) - V_MIN) / (V_MAX - V_MIN)) * (H - PAD_T - PAD_B);
    const pts: Pt[] = points.map((p, i) => [x(i), y(p.value)]);
    const line = smoothPath(pts);
    const area = `${line} L ${x(n - 1).toFixed(2)} ${H - PAD_B} L ${x(0).toFixed(2)} ${H - PAD_B} Z`;
    const dots = pts.map((pt, i) => ({ pt, value: points[i]!.value, i }));
    const last =
      pts.length > 0 ? { pt: pts[pts.length - 1]!, value: points[points.length - 1]!.value } : null;
    return { line, area, dots, last };
  }, [points]);

  return (
    <div className={`ms-ret-chart${animate ? " ms-ret-on" : ""}`}>
      <svg viewBox={`0 0 ${W} ${H}`} className="ms-ret-svg" aria-hidden="true">
        <defs>
          <linearGradient id="ms-ret-fill" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#6366f1" stopOpacity="0.22" />
            <stop offset="100%" stopColor="#6366f1" stopOpacity="0.02" />
          </linearGradient>
        </defs>

        {/* grid */}
        {[60, 80].map((v) => {
          const gy = PAD_T + (1 - (v - V_MIN) / (V_MAX - V_MIN)) * (H - PAD_T - PAD_B);
          return (
            <line
              key={v}
              x1={PAD_L}
              x2={W - PAD_R}
              y1={gy}
              y2={gy}
              stroke="#e2e8f0"
              strokeWidth="1"
              strokeDasharray="3 4"
            />
          );
        })}

        <path className="ms-ret-area" d={area} fill="url(#ms-ret-fill)" />
        <path
          className="ms-ret-line"
          d={line}
          fill="none"
          stroke="#6366f1"
          strokeWidth="2.5"
          strokeLinecap="round"
        />

        {dots.map(({ pt, i }) =>
          i === dots.length - 1 ? null : (
            <circle
              key={i}
              cx={pt[0]}
              cy={pt[1]}
              r="2.5"
              fill="#fff"
              stroke="#a5b4fc"
              strokeWidth="1.5"
              className="ms-ret-dot"
            />
          ),
        )}
        {last && (
          <>
            <circle
              cx={last.pt[0]}
              cy={last.pt[1]}
              r="4.5"
              fill="#6366f1"
              stroke="#fff"
              strokeWidth="2"
              className="ms-ret-dot"
            />
            <text
              x={Math.min(last.pt[0] + 2, W - 4)}
              y={last.pt[1] - 10}
              textAnchor="end"
              className="ms-ret-last-label"
            >
              {last.value}%
            </text>
          </>
        )}
      </svg>

      <div className="ms-ret-weeks">
        {points.map((p, i) => (
          <span
            key={p.week_label}
            className={i === points.length - 1 ? "ms-ret-week ms-ret-week-last" : "ms-ret-week"}
          >
            {p.week_label}
          </span>
        ))}
      </div>
    </div>
  );
};

export default RetentionChart;
