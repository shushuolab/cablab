import type { FC } from "react";
import type { Session, SessionOverview as OverviewType } from "@/types/session";

interface Props {
  session: Session;
  overview: OverviewType;
  onStart: () => void;
}

const SessionOverviewCard: FC<Props> = ({ session, overview, onStart }) => {
  const isReview = session.type === "review";
  return (
    <div className="session-overview">
      <h2>{isReview ? "准备集中复习" : "准备学习"}</h2>
      <p className="session-type">
        {isReview
          ? "集中复习 · 跨目标巩固记忆"
          : session.type === "normal"
            ? "每日会话"
            : session.type}
      </p>

      <div className="overview-stats">
        <div className="overview-stat">
          <span className="stat-value">{overview.new_count}</span>
          <span className="stat-label">新知识</span>
        </div>
        <div className="overview-stat">
          <span className="stat-value">{overview.review_count}</span>
          <span className="stat-label">复习</span>
        </div>
        <div className="overview-stat">
          <span className="stat-value">{overview.estimated_minutes}m</span>
          <span className="stat-label">预计时长</span>
        </div>
      </div>

      <button type="button" className="btn-primary btn-start-learning" onClick={onStart}>
        {isReview ? "开始复习" : "开始学习"}
      </button>
    </div>
  );
};

export default SessionOverviewCard;
