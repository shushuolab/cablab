import type { FC } from "react";
import type { SessionSummary as SessionSummaryType } from "@/types/session";

interface Props {
  summary: SessionSummaryType;
  onFinish: () => void;
}

const SessionSummaryComponent: FC<Props> = ({ summary, onFinish }) => {
  return (
    <div className="session-summary">
      <h2>会话完成！</h2>

      <div className="summary-stats">
        <div className="summary-stat">
          <span className="stat-value">{summary.total_answered}</span>
          <span className="stat-label">答题数</span>
        </div>
        <div className="summary-stat">
          <span className="stat-value">{summary.correct_rate}%</span>
          <span className="stat-label">正确率</span>
        </div>
        {summary.avg_mastery_score !== null && (
          <div className="summary-stat">
            <span className="stat-value">{summary.avg_mastery_score}</span>
            <span className="stat-label">平均掌握度</span>
          </div>
        )}
      </div>

      {summary.mastered_kps.length > 0 && (
        <div className="summary-section mastered">
          <h4>已掌握</h4>
          <ul>
            {summary.mastered_kps.map((kp, idx) => (
              <li key={idx}>{kp}</li>
            ))}
          </ul>
        </div>
      )}

      {summary.weak_kps.length > 0 && (
        <div className="summary-section weak">
          <h4>需要加强</h4>
          <ul>
            {summary.weak_kps.map((kp, idx) => (
              <li key={idx}>{kp}</li>
            ))}
          </ul>
        </div>
      )}

      <button type="button" className="btn-primary" onClick={onFinish}>
        完成
      </button>
    </div>
  );
};

export default SessionSummaryComponent;
