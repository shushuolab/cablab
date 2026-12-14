import { useId, type FC } from "react";

interface Props {
  points: { days: number; value: number }[];
  preliminary: boolean;
  nextReviewAt: string | null;
  evaluatedAt: string;
}

const ForgettingCurve: FC<Props> = ({ points, preliminary, nextReviewAt, evaluatedAt }) => {
  const gradient = useId().replaceAll(":", "");
  const now = Date.parse(evaluatedAt);
  const samples = points.map((p) => ({
    x: 30 + (p.days / 14) * 284,
    y: 18 + ((100 - p.value) / 100) * 96,
  }));
  const first = samples[0];
  let path = first ? `M ${first.x} ${first.y}` : "";
  for (let i = 1; i < samples.length; i++) {
    const a = samples[i - 1];
    const b = samples[i];
    if (!a || !b) continue;
    const offset = (b.x - a.x) * 0.4;
    path += ` C ${a.x + offset} ${a.y}, ${b.x - offset} ${b.y}, ${b.x} ${b.y}`;
  }
  const daysUntilReview = nextReviewAt ? (Date.parse(nextReviewAt) - now) / 86400000 : -1;
  const reviewX =
    daysUntilReview >= 0 && daysUntilReview <= 14 ? 30 + (daysUntilReview / 14) * 284 : null;
  return (
    <div className="memory-curve">
      <div className="memory-section-head">
        <h4>记忆曲线</h4>
        <span className="memory-curve-legend">
          {points.length ? (preliminary ? "初步估计" : "未来预测") : "数据积累中"}
        </span>
      </div>
      <div className="memory-curve-plot">
        <svg
          viewBox="0 0 344 150"
          role="img"
          aria-label={points.length ? "未来两周的记忆预测曲线" : "记忆曲线暂无数据"}
        >
          <defs>
            <linearGradient id={gradient} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="#14b8a6" stopOpacity="0.25" />
              <stop offset="100%" stopColor="#14b8a6" stopOpacity="0.015" />
            </linearGradient>
          </defs>
          {[0, 50, 100].map((v) => (
            <g key={v}>
              <line
                x1="30"
                x2="314"
                y1={18 + (100 - v) * 0.96}
                y2={18 + (100 - v) * 0.96}
                className="memory-grid"
              />
              <text x="19" y={22 + (100 - v) * 0.96} textAnchor="end" className="memory-axis">
                {v}
              </text>
            </g>
          ))}
          {first && (
            <>
              <path d={`${path} L 314 114 L 30 114 Z`} fill={`url(#${gradient})`} />
              <path
                d={path}
                fill="none"
                stroke="#0d9488"
                strokeWidth="2.8"
                strokeLinecap="round"
                strokeDasharray={preliminary ? "5 5" : undefined}
              />
              <circle
                cx={first.x}
                cy={first.y}
                r="5.5"
                fill="#0d9488"
                stroke="var(--color-bg)"
                strokeWidth="3"
              />
              {reviewX !== null && (
                <>
                  <line
                    x1={reviewX}
                    x2={reviewX}
                    y1="12"
                    y2="114"
                    stroke="#d99a27"
                    strokeDasharray="3 4"
                    opacity="0.65"
                  />
                  <text
                    x={Math.max(62, Math.min(286, reviewX))}
                    y="9"
                    textAnchor="middle"
                    className="memory-review-marker"
                  >
                    复习
                  </text>
                </>
              )}
            </>
          )}
          <text x="30" y="138" className="memory-axis">
            现在
          </text>
          <text x="172" y="138" textAnchor="middle" className="memory-axis">
            7 天后
          </text>
          <text x="314" y="138" textAnchor="end" className="memory-axis">
            14 天后
          </text>
        </svg>
        {!points.length && <span className="memory-curve-placeholder">练习后生成</span>}
      </div>
    </div>
  );
};

export default ForgettingCurve;
