import { completeGuide } from "@/stores/onboarding";
import { useNavigate } from "react-router-dom";
import type { OutlineWithPlan } from "@/types/home";
import { useGoalCarousel } from "@/hooks/useGoalCarousel";
import HomeCompanion from "./HomeCompanion";
import UIIcon from "@/components/ui/UIIcon";

interface Props {
  items: OutlineWithPlan[];
  selectedId: string;
  onSelect: (id: string) => void;
  onSwitch: () => void;
  onLearn: (item: OutlineWithPlan) => void;
  onRetry: () => void;
}

export default function HomeGoalCarousel({ items, selectedId, onSelect, ...actions }: Props) {
  const ref = useGoalCarousel(
    items.map((item) => item.outline.id),
    selectedId,
    onSelect,
  );
  return (
    <div
      ref={ref}
      className="home-card-viewport home-card-track"
      role="region"
      aria-roledescription="轮播"
      aria-label="学习目标，可左右滑动切换"
      tabIndex={0}
      data-current-goal={selectedId}
    >
      {items.map((item, index) => (
        <GoalCard
          key={item.outline.id}
          item={item}
          index={index}
          total={items.length}
          active={item.outline.id === selectedId}
          {...actions}
        />
      ))}
    </div>
  );
}

function GoalCard({
  item,
  index,
  total,
  active,
  onSwitch,
  onLearn,
  onRetry,
}: { item: OutlineWithPlan; index: number; total: number; active: boolean } & Pick<
  Props,
  "onSwitch" | "onLearn" | "onRetry"
>) {
  const navigate = useNavigate();
  return (
    <section
      className={`home-study-card home-goal-slide${active ? " is-active" : ""}`}
      data-goal-id={item.outline.id}
      aria-hidden={!active}
      inert={!active}
      aria-label={`${item.outline.domain}，第 ${index + 1} 个，共 ${total} 个目标`}
    >
      <div className="home-card-top">
        <span>当前目标{total > 1 && ` · ${index + 1}/${total}`}</span>
        {total > 1 && (
          <button type="button" className="home-switch" onClick={onSwitch}>
            切换
            <UIIcon name="swap" width="16" height="16" />
          </button>
        )}
      </div>
      <div className="home-card-intro">
        <div>
          <h2 aria-live="polite" aria-atomic="true">
            {item.outline.domain}
          </h2>
          <p>
            {item.loadError
              ? "今日安排暂不可用"
              : item.todayStats
                ? `本目标今日已答 ${item.todayStats.answered} 题`
                : "本目标今日答题统计暂不可用"}
          </p>
        </div>
        <div
          className="home-goal-conversation"
          data-guide={active ? "goal-conversation" : undefined}
        >
          <HomeCompanion
            onOpen={() => {
              completeGuide("goal-conversation");
              navigate(`/outlines/${item.outline.id}/guided`);
            }}
          />
        </div>
      </div>
      {item.loadError ? (
        <p className="home-card-status">{item.loadError}</p>
      ) : item.pendingCount > 0 ? (
        <div className="home-card-count">
          <p>
            待学 <strong>{item.pendingCount}</strong> 题
            {item.dailyOverview && <span> · 约 {item.dailyOverview.estimated_minutes} 分钟</span>}
          </p>
          {item.dailyOverview && (
            <small>
              复习 {item.dailyOverview.review_count} 题 · 新知 {item.dailyOverview.new_count} 题
            </small>
          )}
        </div>
      ) : (
        <div className="home-card-count">
          <p>
            <UIIcon name="check" />
            今日已完成
          </p>
          {item.todayStats && (
            <small>
              新学 {item.todayStats.new_count} 题 · 复习 {item.todayStats.review_count} 题 · 正确率{" "}
              {item.todayStats.correct_rate.toFixed(0)}%
            </small>
          )}
        </div>
      )}
      <button
        type="button"
        className="home-study-action"
        disabled={!item.loadError && item.pendingCount === 0 && !item.todaySessionId}
        onClick={() => (item.loadError ? onRetry() : onLearn(item))}
      >
        {item.loadError
          ? "重新加载"
          : item.pendingCount === 0
            ? item.todaySessionId
              ? "今日回顾"
              : "今日已完成"
            : (item.todayStats?.answered ?? 0) > 0
              ? "继续学习"
              : "开始学习"}
        {(item.loadError || item.pendingCount > 0 || item.todaySessionId) && (
          <UIIcon name="arrow" />
        )}
      </button>
    </section>
  );
}
