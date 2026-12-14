import { completeGuide } from "@/stores/onboarding";
import { useEffect, useRef, useState } from "react";
import type { FC, MouseEvent } from "react";

import { useScrollSnap } from "@/hooks/useScrollSnap";
import type { OutlineWithPlan } from "@/types/home";
import type { MasteryDashboard } from "@/types/mastery";
import HomeCarouselDots from "./HomeCarouselDots";
import MascotArt from "./MascotArt";
import OutlineSettingsSheet from "./OutlineSettingsSheet";
import type { OutlineSettingsTarget } from "./OutlineSettingsSheet";

/** 记忆三态在浅色卡片上的取色,与掌握页 LIGHT_COLOR 同源。 */
const HEALTH_COLOR = { solid: "#10b981", due: "#f59e0b", fading: "#ef4444" };

const DOMAIN_ICONS = ["🧠", "🌿", "🚀", "🌊", "💡", "🔥"];

function getIconForDomain(domain: string): string {
  let hash = 0;
  for (let i = 0; i < domain.length; i++) {
    hash = domain.charCodeAt(i) + ((hash << 5) - hash);
  }
  const index = Math.abs(hash) % DOMAIN_ICONS.length;
  return DOMAIN_ICONS[index] ?? "🧠";
}

interface HomeOutlineCarouselProps {
  outlines: OutlineWithPlan[];
  /** 掌握页 dashboard: 卡片记忆状态条的数据源; 拉取失败为 null 时状态条整体隐藏 */
  mastery: MasteryDashboard | null;
  onLearn: (planId: string) => void;
  onDetail: (outlineId: string) => void;
  onCreate: () => void;
  onDelete?: () => void;
  onViewSummary?: (sessionId: string) => void;
}

const HomeOutlineCarousel: FC<HomeOutlineCarouselProps> = ({
  outlines,
  mastery,
  onLearn,
  onDetail,
  onCreate,
  onDelete,
  onViewSummary,
}) => {
  // 右上角「配置」入口: 学习模式切换 + 删除目标 (sheet 内二次确认)
  const [settingsTarget, setSettingsTarget] = useState<OutlineSettingsTarget | null>(null);

  // When no outlines exist, show a create card inside the carousel as the empty state.
  const showCreateCard = outlines.length === 0;
  const itemCount = outlines.length + (showCreateCard ? 1 : 0);
  const { containerRef, activeIndex, progress, scrollToIndex } = useScrollSnap({ itemCount });

  // 列表按 created_at 倒序，最新卡片始终在头部。首页先用 localStorage 缓存
  // 渲染（新卡片不在其中），后台刷新后新卡片被前插到 index 0——此时若滚动
  // 位置被浏览器锚定补偿过（或用户已滑走），显式滚回 index 0，确保创建目标
  // 后返回首页总是落在最新出现的卡片上。
  const headId = outlines[0]?.outline.id ?? null;
  const prevHeadIdRef = useRef<string | null>(headId);
  useEffect(() => {
    const prevHeadId = prevHeadIdRef.current;
    prevHeadIdRef.current = headId;
    if (prevHeadId !== null && headId !== null && prevHeadId !== headId) {
      scrollToIndex(0);
    }
  }, [headId, scrollToIndex]);

  const handleCtaClick = (e: MouseEvent<HTMLButtonElement>, item: OutlineWithPlan) => {
    e.stopPropagation();
    if (!item.hasPlan) {
      onCreate();
      return;
    }
    // Today's learning done — always open the summary page for review
    if (item.pendingCount === 0 && item.todaySessionId) {
      onViewSummary?.(item.todaySessionId);
      return;
    }
    if (item.pendingCount === 0 || !item.planId) {
      return;
    }
    onLearn(item.planId);
  };

  return (
    <div className="home-carousel-section">
      <div
        ref={containerRef}
        className="home-carousel"
        role="region"
        aria-roledescription="carousel"
        aria-label="我的知识目标"
      >
        {outlines.map(
          (
            { outline, hasPlan, planId, pendingCount, dailyOverview, todayStats, todaySessionId },
            index,
          ) => {
            const icon = getIconForDomain(outline.domain);

            // 记忆状态(与掌握页同源): 该目标三档计数; mastery 为 null 时状态条整体隐藏
            const goalKps = mastery?.kps.filter((k) => k.outline_id === outline.id) ?? [];
            const health = mastery
              ? {
                  n: goalKps.length,
                  fading: goalKps.filter((k) => k.state === "fading").length,
                  due: goalKps.filter((k) => k.state === "due").length,
                }
              : null;
            const solid = health ? health.n - health.fading - health.due : 0;

            // 今日答过题的目标显示「继续学习」，否则显示「开始学习」——
            // 按自然日重置（todayStats.answered 为该计划今日答题数），
            // 每天首次打开时即使历史上答过题也回到「开始学习」
            let ctaText = (todayStats?.answered ?? 0) > 0 ? "继续学习" : "开始学习";
            let ctaDisabled = false;
            if (!hasPlan) {
              ctaText = "重新创建";
            } else if (pendingCount === 0) {
              if (todaySessionId) {
                ctaText = "今日回顾";
              } else {
                ctaText = "今日已完成";
                ctaDisabled = true;
              }
            }

            const handleCardOpen = () => {
              completeGuide("summary-entry");
              onDetail(outline.id);
            };

            return (
              <div key={outline.id} className="home-carousel-slide" data-index={index}>
                <div
                  className="home-carousel-card"
                  aria-label={`${outline.domain} 学习目标`}
                  role="button"
                  tabIndex={0}
                  onClick={handleCardOpen}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      handleCardOpen();
                    }
                  }}
                >
                  <div className="home-carousel-card-header">
                    <span className="home-carousel-card-icon" aria-hidden="true">
                      {icon}
                    </span>
                    <span
                      data-guide={index === 0 ? "summary-entry" : undefined}
                      className="home-carousel-card-domain"
                    >
                      {outline.domain}
                    </span>
                    <button
                      type="button"
                      className="home-carousel-card-action"
                      aria-label="配置目标"
                      onClick={(e) => {
                        e.stopPropagation();
                        setSettingsTarget({
                          id: outline.id,
                          domain: outline.domain,
                          mode: outline.learning_mode ?? "question_first",
                        });
                      }}
                    >
                      <svg
                        width="16"
                        height="16"
                        viewBox="0 0 24 24"
                        fill="none"
                        stroke="currentColor"
                        strokeWidth="2"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                      >
                        <circle cx="12" cy="12" r="3" />
                        <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-2 2 2 2 0 0 1-2-2v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 2 2v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2 2 2 2 0 0 1-2 2h-.09a1.65 1.65 0 0 0-1.51 1z" />
                      </svg>
                    </button>
                  </div>

                  <div className="home-carousel-card-body">
                    {/* 记忆状态条: 与掌握页 GoalHealth 同款堆叠条(fading→due→solid) */}
                    {health && (
                      <div className="home-card-health">
                        <div className="home-card-health-bar" aria-hidden="true">
                          {health.n > 0 && (
                            <>
                              <span
                                className="home-card-health-seg"
                                style={{
                                  width: `${(health.fading / health.n) * 100}%`,
                                  background: HEALTH_COLOR.fading,
                                }}
                              />
                              <span
                                className="home-card-health-seg"
                                style={{
                                  width: `${(health.due / health.n) * 100}%`,
                                  background: HEALTH_COLOR.due,
                                }}
                              />
                              <span
                                className="home-card-health-seg"
                                style={{
                                  width: `${(solid / health.n) * 100}%`,
                                  background: HEALTH_COLOR.solid,
                                }}
                              />
                            </>
                          )}
                        </div>
                        <div className="home-card-health-text">
                          {health.n > 0 ? (
                            <>
                              <span>
                                <i style={{ background: HEALTH_COLOR.solid }} />
                                {solid} 牢固
                              </span>
                              <span className={health.due > 0 ? "" : "home-card-health-zero"}>
                                <i style={{ background: HEALTH_COLOR.due }} />
                                {health.due} 今日到期
                              </span>
                              <span className={health.fading > 0 ? "" : "home-card-health-zero"}>
                                <i style={{ background: HEALTH_COLOR.fading }} />
                                {health.fading} 消退中
                              </span>
                            </>
                          ) : (
                            <span>{outline.kp_stats.total} 个知识点 · 尚未开始</span>
                          )}
                        </div>
                      </div>
                    )}

                    {pendingCount > 0 && dailyOverview ? (
                      <div className="today-section">
                        <div className="today-tiles">
                          <div className="today-tile">
                            <svg
                              className="today-tile-icon"
                              viewBox="0 0 24 24"
                              fill="none"
                              stroke="currentColor"
                              strokeWidth="2.2"
                              strokeLinecap="round"
                              strokeLinejoin="round"
                              aria-hidden="true"
                            >
                              <circle cx="12" cy="12" r="10" />
                              <path d="M8 12h8" />
                            </svg>
                            <span className="today-tile-value">{pendingCount}</span>
                            <span className="today-tile-label">待学</span>
                          </div>
                          <div className="today-tile">
                            <svg
                              className="today-tile-icon today-tile-icon--new"
                              viewBox="0 0 24 24"
                              fill="none"
                              stroke="currentColor"
                              strokeWidth="2.2"
                              strokeLinecap="round"
                              strokeLinejoin="round"
                              aria-hidden="true"
                            >
                              <path d="M12 2l2.4 7.4H22l-6.2 4.5 2.4 7.4L12 16.8l-6.2 4.5 2.4-7.4L2 9.4h7.6z" />
                            </svg>
                            <span className="today-tile-value">{dailyOverview.new_count}</span>
                            <span className="today-tile-label">新知</span>
                          </div>
                          <div className="today-tile">
                            <svg
                              className="today-tile-icon today-tile-icon--review"
                              viewBox="0 0 24 24"
                              fill="none"
                              stroke="currentColor"
                              strokeWidth="2.2"
                              strokeLinecap="round"
                              strokeLinejoin="round"
                              aria-hidden="true"
                            >
                              <path d="M21 2v6h-6" />
                              <path d="M3 12a9 9 0 0 1 15-6.7L21 8" />
                              <path d="M3 22v-6h6" />
                              <path d="M21 12a9 9 0 0 1-15 6.7L3 16" />
                            </svg>
                            <span className="today-tile-value">{dailyOverview.review_count}</span>
                            <span className="today-tile-label">复习</span>
                          </div>
                          <div className="today-tile">
                            <svg
                              className="today-tile-icon today-tile-icon--time"
                              viewBox="0 0 24 24"
                              fill="none"
                              stroke="currentColor"
                              strokeWidth="2.2"
                              strokeLinecap="round"
                              strokeLinejoin="round"
                              aria-hidden="true"
                            >
                              <circle cx="12" cy="12" r="10" />
                              <path d="M12 6v6l4 2" />
                            </svg>
                            <span className="today-tile-value">
                              {dailyOverview.estimated_minutes}
                              <sub className="today-tile-unit">m</sub>
                            </span>
                            <span className="today-tile-label">预计</span>
                          </div>
                        </div>
                      </div>
                    ) : pendingCount === 0 && todayStats ? (
                      <div className="today-section">
                        <div className="today-tiles">
                          <div className="today-tile today-tile--completed">
                            <svg
                              className="today-tile-icon today-tile-icon--completed"
                              viewBox="0 0 24 24"
                              fill="none"
                              stroke="currentColor"
                              strokeWidth="2.2"
                              strokeLinecap="round"
                              strokeLinejoin="round"
                              aria-hidden="true"
                            >
                              <circle cx="12" cy="12" r="10" />
                              <path d="M9 12l2 2 4-4" />
                            </svg>
                            <span className="today-tile-value">{todayStats.answered}</span>
                            <span className="today-tile-label">完成</span>
                          </div>
                          <div className="today-tile">
                            <svg
                              className="today-tile-icon today-tile-icon--new"
                              viewBox="0 0 24 24"
                              fill="none"
                              stroke="currentColor"
                              strokeWidth="2.2"
                              strokeLinecap="round"
                              strokeLinejoin="round"
                              aria-hidden="true"
                            >
                              <path d="M12 2l2.4 7.4H22l-6.2 4.5 2.4 7.4L12 16.8l-6.2 4.5 2.4-7.4L2 9.4h7.6z" />
                            </svg>
                            <span className="today-tile-value">{todayStats.new_count}</span>
                            <span className="today-tile-label">新学</span>
                          </div>
                          <div className="today-tile">
                            <svg
                              className="today-tile-icon today-tile-icon--review"
                              viewBox="0 0 24 24"
                              fill="none"
                              stroke="currentColor"
                              strokeWidth="2.2"
                              strokeLinecap="round"
                              strokeLinejoin="round"
                              aria-hidden="true"
                            >
                              <path d="M21 2v6h-6" />
                              <path d="M3 12a9 9 0 0 1 15-6.7L21 8" />
                              <path d="M3 22v-6h6" />
                              <path d="M21 12a9 9 0 0 1-15 6.7L3 16" />
                            </svg>
                            <span className="today-tile-value">{todayStats.review_count}</span>
                            <span className="today-tile-label">复习</span>
                          </div>
                          <div className="today-tile">
                            <svg
                              className="today-tile-icon today-tile-icon--accuracy"
                              viewBox="0 0 24 24"
                              fill="none"
                              stroke="currentColor"
                              strokeWidth="2.2"
                              strokeLinecap="round"
                              strokeLinejoin="round"
                              aria-hidden="true"
                            >
                              <circle cx="12" cy="12" r="10" />
                              <circle cx="12" cy="12" r="6" />
                              <circle cx="12" cy="12" r="2" />
                            </svg>
                            <span className="today-tile-value">
                              {todayStats.correct_rate.toFixed(0)}
                              <sub className="today-tile-unit">%</sub>
                            </span>
                            <span className="today-tile-label">正确率</span>
                          </div>
                        </div>
                      </div>
                    ) : pendingCount > 0 ? (
                      <div className="home-carousel-card-pending">
                        今日待学 <span className="pending-num">{pendingCount}</span> 题
                      </div>
                    ) : (
                      <div className="home-carousel-card-pending home-carousel-card-done">
                        今日已完成
                      </div>
                    )}
                  </div>

                  <button
                    type="button"
                    className="home-carousel-card-cta"
                    disabled={ctaDisabled}
                    onClick={(e) =>
                      handleCtaClick(e, {
                        outline,
                        hasPlan,
                        planId,
                        pendingCount,
                        todaySessionId,
                      })
                    }
                  >
                    {ctaText}
                  </button>
                </div>
              </div>
            );
          },
        )}

        {showCreateCard && (
          <div className="home-carousel-slide" data-index={outlines.length}>
            <div className="home-carousel-card home-carousel-card-create">
              <div className="home-carousel-create-content">
                {/* 吉祥物「小环」替代加号: 形象与悬浮吉祥物一致但不可拖拽, 点击即创建 */}
                <button
                  type="button"
                  className="home-carousel-create-mascot"
                  aria-label="创建新的学习目标"
                  onClick={onCreate}
                >
                  <MascotArt />
                </button>
                <div className="home-carousel-create-title">点我开始创建目标吧~</div>
                <div className="home-carousel-create-subtitle">
                  设定一个学习方向，AI 将帮你规划知识路径
                </div>
              </div>
            </div>
          </div>
        )}
      </div>

      <HomeCarouselDots
        itemCount={itemCount}
        progress={progress}
        activeIndex={activeIndex}
        onDotClick={scrollToIndex}
      />

      <OutlineSettingsSheet
        target={settingsTarget}
        onClose={() => setSettingsTarget(null)}
        onChanged={() => onDelete?.()}
      />
    </div>
  );
};

export default HomeOutlineCarousel;
