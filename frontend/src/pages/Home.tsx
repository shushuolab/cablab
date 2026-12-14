import { useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useAuthStore } from "@/stores/auth";
import { useGuidedOutlineStore } from "@/stores/guidedOutline";
import { refreshHomeData, type HomeCachePayload } from "@/utils/homeCache";
import { useCachedRefresh } from "@/hooks/useCachedRefresh";
import { useIsMounted } from "@/hooks/useIsMounted";
import { readCurrentGoal, rememberCurrentGoal, resolveCurrentGoal } from "@/utils/currentGoal";
import { completeGuide } from "@/stores/onboarding";
import type { OutlineWithPlan } from "@/types/home";
import GuideHint from "@/components/onboarding/GuideHint";
import OutlineSettingsSheet, {
  type OutlineSettingsTarget,
} from "@/components/home/OutlineSettingsSheet";
import HomeCompanion from "@/components/home/HomeCompanion";
import HomeGoalCarousel from "@/components/home/HomeGoalCarousel";
import CheckInCalendarSheet from "@/components/home/CheckInCalendarSheet";
import PageHeader from "@/components/PageHeader";
import PageLoading from "@/components/PageLoading";
import BottomSheet from "@/components/ui/BottomSheet";
import StateView from "@/components/ui/StateView";
import UIIcon from "@/components/ui/UIIcon";
import PressButton from "@/components/ui/PressButton";
import { TabBrandRow, TabPageHeading } from "@/components/TabPageHeader";

function goalIcon(domain: string): "book" | "chat" | "code" {
  if (/python|java|typescript|javascript|dart|编程|代码|开发/i.test(domain)) return "code";
  if (/沟通|表达|演讲|谈判|交流/.test(domain)) return "chat";
  return "book";
}

function goalStatus(item: OutlineWithPlan): string {
  if (item.loadError) return "今日安排暂不可用";
  return item.pendingCount > 0 ? `今日待学 ${item.pendingCount} 题` : "今日已完成";
}

export default function Home({ allGoals = false }: { allGoals?: boolean }) {
  const scope = useAuthStore((s) => s.user?.id ?? "anonymous");
  return <HomeContent key={scope} scope={scope} allGoals={allGoals} />;
}

function HomeContent({ scope, allGoals }: { scope: string; allGoals: boolean }) {
  const navigate = useNavigate();
  const location = useLocation();
  const isMounted = useIsMounted();
  const { data, loading, error, refresh } = useCachedRefresh<HomeCachePayload>(
    { namespace: "home", version: 11, scope, fetcher: refreshHomeData, sameLocalDay: true },
    [location.key],
  );
  const [selected, setSelected] = useState(() => readCurrentGoal(scope));
  const [switching, setSwitching] = useState(false);
  const [calendarOpen, setCalendarOpen] = useState(false);
  const [settings, setSettings] = useState<OutlineSettingsTarget | null>(null);
  const [creating, setCreating] = useState(false);
  const creatingRef = useRef(false);
  const outlines = data?.outlines ?? [];
  const current = resolveCurrentGoal(outlines, selected);
  const currentId = current?.outline.id;
  useEffect(() => {
    // 旧缓存可能尚未包含上次选中的新目标，不能用临时回退项覆盖这份选择。
    if (!allGoals && currentId && (!selected || currentId === selected)) {
      rememberCurrentGoal(scope, currentId);
    }
  }, [scope, currentId, selected, allGoals]);
  const selectGoal = (id: string) => {
    rememberCurrentGoal(scope, id);
    setSelected(id);
  };

  const create = async (topic?: string) => {
    if (creatingRef.current) return;
    creatingRef.current = true;
    setCreating(true);
    creatingRef.current = false;
    setCreating(false);
    if (!isMounted.current) return;
    useGuidedOutlineStore.getState().reset();
    navigate("/outlines/new/guided", { state: topic ? { topic } : null });
  };
  const openDetail = (id: string) => {
    completeGuide("summary-entry");
    navigate(`/outlines/${id}`);
  };
  const openSettings = (item: OutlineWithPlan) =>
    setSettings({
      id: item.outline.id,
      domain: item.outline.domain,
      mode: item.outline.learning_mode ?? "question_first",
    });
  const hasGoals = outlines.length > 0;
  const stats = data?.stats;
  const today = new Date();
  const date = `${new Intl.DateTimeFormat("zh-CN", { month: "long", day: "numeric" }).format(today)} · ${new Intl.DateTimeFormat("zh-CN", { weekday: "short" }).format(today)}`;
  const visible = allGoals ? outlines : outlines.slice(0, 3);
  const learn = (item: OutlineWithPlan) => {
    if (item.loadError) return;
    if (item.pendingCount === 0 && item.todaySessionId)
      navigate(`/learn/summary/${item.todaySessionId}`);
    else if (item.pendingCount > 0 && item.planId)
      navigate(`/learn?plan_id=${item.planId}&auto_start=1`);
  };

  return (
    <div className="page tab-page home-v2">
      {allGoals ? (
        <PageHeader title="全部目标" />
      ) : (
        <TabBrandRow
          className="home-brand"
          actions={
            hasGoals && (
              <PressButton
                type="button"
                className="ui-text-button home-create-action"
                disabled={creating}
                onClick={() => void create()}
              >
                <UIIcon name="plus" />
                新建
              </PressButton>
            )
          }
        />
      )}
      {loading && !data ? (
        <PageLoading message="正在加载目标…" tall />
      ) : !data ? (
        <StateView
          error
          title="暂时无法加载"
          message="请检查网络后重试"
          action={
            <button type="button" className="btn-primary" onClick={() => void refresh()}>
              重新加载
            </button>
          }
        />
      ) : (
        <>
          {error && (
            <div className="home-refresh-error" role="status">
              刷新失败，当前显示上次内容
              <button className="ui-text-button" onClick={() => void refresh()}>
                重试
              </button>
            </div>
          )}
          {!allGoals && (
            <>
              <TabPageHeading
                className="home-heading"
                title={hasGoals ? "今日学习" : "开启学习"}
                subtitle={hasGoals ? date : "从一个目标开始"}
              />
              {hasGoals && stats && (
                <div className="home-daily">
                  <div>
                    <span>今日已答</span>
                    <strong>
                      {stats.today_completed_count}
                      <small>
                        {stats.today_target_questions > 0 ? `/${stats.today_target_questions}` : ""}{" "}
                        题
                      </small>
                    </strong>
                  </div>
                  <PressButton
                    className="home-check-in-entry"
                    aria-label={`查看打卡日历，连续学习 ${stats.streak.current} 天`}
                    aria-haspopup="dialog"
                    aria-expanded={calendarOpen}
                    onClick={() => setCalendarOpen(true)}
                  >
                    <UIIcon name="calendar" />
                    <span>
                      连续 <strong>{stats.streak.current}</strong> 天
                    </span>
                  </PressButton>
                  {stats.today_target_questions > 0 && (
                    <progress
                      value={Math.min(stats.today_completed_count, stats.today_target_questions)}
                      max={stats.today_target_questions}
                      aria-label="今日总答题进度"
                    />
                  )}
                </div>
              )}
              {hasGoals && !stats && (
                <div className="home-refresh-error">
                  学习统计暂不可用
                  <button className="ui-text-button" onClick={() => void refresh()}>
                    重试
                  </button>
                </div>
              )}
              {current ? (
                <HomeGoalCarousel
                  items={outlines}
                  selectedId={current.outline.id}
                  onSelect={selectGoal}
                  onSwitch={() => setSwitching(true)}
                  onLearn={learn}
                  onRetry={() => void refresh()}
                />
              ) : (
                <section className="home-study-card home-welcome">
                  <div className="home-card-intro">
                    <div>
                      <h2>创建第一个目标</h2>
                      <p>
                        告诉 AI 你想学什么，
                        <br />
                        为你制定计划并安排复习。
                      </p>
                    </div>
                    <HomeCompanion />
                  </div>
                  <button
                    type="button"
                    className="home-study-action"
                    disabled={creating}
                    onClick={() => void create()}
                  >
                    {creating ? "请稍候…" : "创建学习目标"}
                    <UIIcon name="arrow" />
                  </button>
                  <p className="home-welcome-hint">通过简短对话，明确学习方向</p>
                </section>
              )}
              {!hasGoals && (
                <>
                  <h2 className="home-section-title">试试这些方向</h2>
                  <div className="home-topics">
                    {["日常英语", "沟通表达", "Python 入门"].map((topic, i) => (
                      <button
                        key={topic}
                        type="button"
                        disabled={creating}
                        onClick={() => void create(topic)}
                      >
                        <span className="home-topic-icon">
                          <UIIcon name={i === 0 ? "book" : i === 1 ? "chat" : "code"} />
                        </span>
                        <span>{topic}</span>
                        <small>{["提升听说读写", "更自信地交流", "从零开始上手"][i]}</small>
                      </button>
                    ))}
                  </div>
                  <section className="home-process">
                    <h2>学习流程</h2>
                    <div className="home-process-steps">
                      {(["target", "file", "cap"] as const).map((icon, i) => (
                        <div key={icon}>
                          <span className="home-topic-icon">
                            <UIIcon name={icon} />
                          </span>
                          <strong>{["确定目标", "制定计划", "学习与复习"][i]}</strong>
                          <small>
                            {
                              ["告诉 AI 你想学什么", "安排学习内容和复习", "按计划学习，逐步提升"][
                                i
                              ]
                            }
                          </small>
                        </div>
                      ))}
                    </div>
                  </section>
                </>
              )}
            </>
          )}
          {hasGoals && (
            <section className="home-goals">
              <div className="home-section-heading">
                <h2>{allGoals ? `共 ${outlines.length} 个目标` : "我的目标"}</h2>
                {!allGoals && outlines.length > 3 && (
                  <button
                    type="button"
                    className="ui-text-button"
                    onClick={() => navigate("/outlines")}
                  >
                    所有目标
                    <UIIcon name="next" />
                  </button>
                )}
              </div>
              <div className="home-goal-list">
                {visible.map((item, i) => (
                  <div className="home-goal-row" key={item.outline.id}>
                    <button
                      type="button"
                      className="home-goal-detail"
                      onClick={() => openDetail(item.outline.id)}
                    >
                      <span className="home-goal-icon">
                        <UIIcon name={goalIcon(item.outline.domain)} />
                      </span>
                      <span className="home-goal-copy">
                        <strong data-guide={!allGoals && i === 0 ? "summary-entry" : undefined}>
                          {item.outline.domain}
                        </strong>
                        <small>{goalStatus(item)}</small>
                      </span>
                      <UIIcon name="next" />
                    </button>
                    <button
                      type="button"
                      className="ui-icon-button home-goal-more"
                      aria-label={`配置${item.outline.domain}`}
                      onClick={() => openSettings(item)}
                    >
                      <UIIcon name="more" />
                    </button>
                  </div>
                ))}
              </div>
            </section>
          )}
          {allGoals && !hasGoals && <StateView title="暂无目标" message="返回首页创建学习目标" />}
          {!allGoals && stats && stats.total_answers > 0 && (
            <p className="home-lifetime">
              累计答题 {stats.total_answers.toLocaleString()} 次<span>·</span>正确率{" "}
              {stats.total_correct_rate.toFixed(0)}%
            </p>
          )}
        </>
      )}
      {!allGoals && !loading && hasGoals && (
        <>
          <GuideHint
            compact
            id="goal-conversation"
            title="目标对话"
            target='[data-guide="goal-conversation"]'
            priority={20}
            group="home-entry"
          >
            点这里，调整学习内容和偏好。
          </GuideHint>
          <GuideHint
            id="summary-entry"
            title="学习小结"
            target='[data-guide="summary-entry"]'
            group="home-entry"
          >
            查看这个目标下各知识点的学习积累。
          </GuideHint>
        </>
      )}
      {calendarOpen && (
        <CheckInCalendarSheet scope={scope} onClose={() => setCalendarOpen(false)} />
      )}
      {switching && (
        <BottomSheet title="切换目标" onClose={() => setSwitching(false)}>
          <div className="home-switch-list">
            {outlines.map((item) => (
              <button
                type="button"
                key={item.outline.id}
                className="home-switch-option"
                aria-pressed={currentId === item.outline.id}
                onClick={() => {
                  selectGoal(item.outline.id);
                  setSwitching(false);
                }}
              >
                <span className="home-goal-icon">
                  <UIIcon name={goalIcon(item.outline.domain)} />
                </span>
                <span className="home-goal-copy">
                  <strong>{item.outline.domain}</strong>
                  <small>{goalStatus(item)}</small>
                </span>
                {currentId === item.outline.id && (
                  <span className="home-current-mark">
                    当前
                    <UIIcon name="check" />
                  </span>
                )}
              </button>
            ))}
          </div>
        </BottomSheet>
      )}
      <OutlineSettingsSheet
        target={settings}
        onClose={() => setSettings(null)}
        onChanged={() => void refresh()}
      />
    </div>
  );
}
