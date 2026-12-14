import PressButton from "@/components/ui/PressButton";
import { useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import type { GoalMastery, KpMastery, MasteryDashboard } from "@/types/mastery";
import { fetchMastery } from "@/services/mastery";
import * as sessionApi from "@/services/session";
import { useAuthStore } from "@/stores/auth";
import { useToastStore } from "@/stores/toast";
import { useCachedRefresh } from "@/hooks/useCachedRefresh";
import { useIsMounted } from "@/hooks/useIsMounted";
import PageLoading from "@/components/PageLoading";
import UIIcon from "@/components/ui/UIIcon";
import StateView from "@/components/ui/StateView";
import RetentionChart from "@/components/mastery/RetentionChart";
import KpSheet from "@/components/mastery/KpSheet";
import PendingMasteryInfo from "@/components/mastery/PendingMasteryInfo";
import MasteryHelpSheet from "@/components/mastery/MasteryHelpSheet";
import { forecastText, masteryNumber } from "@/utils/masteryForecast";
import { TabBrandRow, TabPageHeading } from "@/components/TabPageHeader";

type Filter = "all" | "review" | "pending";

function reviewDate(value: string | null): string {
  return value
    ? `${new Date(value).toLocaleDateString("zh-CN", { month: "numeric", day: "numeric", timeZone: "Asia/Shanghai" })}复习`
    : "按时复习";
}

function goalIcon(title: string): "code" | "chat" | "book" {
  if (/jvm|java|linux|mysql|python|代码|编程/i.test(title)) return "code";
  return /沟通|表达|交流|演讲/.test(title) ? "chat" : "book";
}

export default function Mastery() {
  const scope = useAuthStore((s) => s.user?.id ?? "anonymous");
  return <MasteryContent key={scope} scope={scope} />;
}

function MasteryContent({ scope }: { scope: string }) {
  const navigate = useNavigate();
  const location = useLocation();
  const showToast = useToastStore((s) => s.showToast);
  const mounted = useIsMounted();
  const { data, loading, error, refresh } = useCachedRefresh<MasteryDashboard>(
    {
      namespace: "mastery",
      version: 7,
      scope,
      fetcher: fetchMastery,
      sameLocalDay: true,
      reportRefreshError: true,
    },
    [location.key],
  );
  const [expanded, setExpanded] = useState<string | null>(null);
  const [filter, setFilter] = useState<Filter>("all");
  const [visible, setVisible] = useState(6);
  const [selected, setSelected] = useState<KpMastery | null>(null);
  const [help, setHelp] = useState(false);
  const [retentionOpen, setRetentionOpen] = useState(false);
  const [starting, setStarting] = useState<string | null>(null);
  const startingRef = useRef(false);
  const [checkedAt, setCheckedAt] = useState(() => Date.now());

  useEffect(() => {
    const onVisible = () => {
      if (document.visibilityState === "visible") {
        setCheckedAt(Date.now());
        void refresh();
      }
    };
    document.addEventListener("visibilitychange", onVisible);
    const timer = window.setInterval(onVisible, 60_000);
    return () => {
      document.removeEventListener("visibilitychange", onVisible);
      window.clearInterval(timer);
    };
  }, [refresh]);

  const goals = data?.goals ?? [];
  const featured = goals.find(
    (g) =>
      g.status === "active" &&
      (g.daily_remaining > 0 || g.review_questions > 0 || g.review_session_id),
  );
  const stale =
    error || !!(data && checkedAt - new Date(data.overview.updated_at).getTime() > 120_000);

  async function start(goal?: GoalMastery, kp?: KpMastery) {
    if (startingRef.current) return;
    const owner = goal ?? goals.find((g) => g.outline_id === kp?.outline_id);
    if (owner && owner.daily_remaining > 0) {
      if (!owner.plan_id) {
        showToast("学习计划暂不可用，请刷新后重试");
        void refresh();
        return;
      }
      navigate(`/learn?plan_id=${owner.plan_id}&auto_start=1`);
      return;
    }
    startingRef.current = true;
    setStarting(kp?.id ?? goal?.outline_id ?? "all");
    try {
      const session = kp
        ? await sessionApi.createReviewSession(kp.id)
        : goal?.review_session_id
          ? { id: goal.review_session_id }
          : await sessionApi.createReviewSession(undefined, goal?.outline_id);
      if (mounted.current) navigate(`/learn?session_id=${session.id}`);
    } catch (e) {
      if (mounted.current) {
        showToast(e instanceof Error ? e.message : "暂时无法开始，请重试");
        void refresh();
      }
    } finally {
      startingRef.current = false;
      if (mounted.current) setStarting(null);
    }
  }

  function toggle(id: string) {
    setExpanded(expanded === id ? null : id);
    setFilter("all");
    setVisible(6);
  }

  return (
    <div className="page mastery-goals">
      <TabBrandRow
        className="mg-brand"
        actions={
          <PressButton
            type="button"
            className="ui-icon-button mg-help"
            onClick={() => setHelp(true)}
            aria-label="掌握度说明"
          >
            ?
          </PressButton>
        }
      />
      <TabPageHeading className="mg-heading" title="掌握" subtitle="每个目标，都有自己的进步" />
      {loading && !data ? (
        <PageLoading />
      ) : !data ? (
        <StateView
          error
          title="暂时无法加载"
          message="请检查网络后重试"
          action={
            <PressButton type="button" className="mg-primary" onClick={() => void refresh()}>
              重新加载
            </PressButton>
          }
        />
      ) : (
        <>
          {stale && (
            <div className="mg-refresh" role="status">
              <span>数据待更新，提升预测暂不可用</span>
              <PressButton type="button" onClick={() => void refresh()}>
                刷新
              </PressButton>
            </div>
          )}
          {goals.length === 0 ? (
            <StateView
              title="从一个学习目标开始"
              message="完成练习后，在这里查看掌握情况"
              action={
                <PressButton type="button" className="mg-primary" onClick={() => navigate("/")}>
                  前往首页
                  <UIIcon name="arrow" />
                </PressButton>
              }
            />
          ) : (
            <>
              <div className="mg-overview">
                <span>{goals.length} 个目标</span>
                <span>·</span>
                <span>{goals.reduce((n, g) => n + g.practiced_kps, 0)} 个知识点已练</span>
              </div>
              <div className="mg-goals">
                {goals.map((goal) => {
                  const isOpen = expanded === goal.outline_id;
                  const paused = goal.status === "paused";
                  const items = data.kps.filter((k) => k.outline_id === goal.outline_id);
                  const shown = items.filter(
                    (k) =>
                      filter === "all" ||
                      (filter === "review" ? k.state !== "solid" : k.needs_verification),
                  );
                  const dailyPending = goal.daily_remaining > 0;
                  const dailyLabel =
                    goal.daily_status === "in_progress" ? "继续今日学习" : "开始今日学习";
                  const canReview = !!(goal.review_questions || goal.review_session_id);
                  const canAct = !paused && (dailyPending || canReview);
                  const prominent = featured?.outline_id === goal.outline_id || isOpen;
                  const label = dailyPending
                    ? dailyLabel
                    : goal.review_session_id
                      ? "继续复习"
                      : "补充练习";
                  const busy = starting === goal.outline_id;
                  return (
                    <section className={`mg-goal${isOpen ? " is-open" : ""}`} key={goal.outline_id}>
                      <div className="mg-goal-header">
                        <PressButton
                          type="button"
                          className="mg-goal-toggle"
                          onClick={() => toggle(goal.outline_id)}
                          aria-expanded={isOpen}
                          aria-controls={isOpen ? `goal-${goal.outline_id}` : undefined}
                        >
                          <span className="mg-goal-top">
                            <span className="mg-goal-icon">
                              <UIIcon name={goalIcon(goal.title)} />
                            </span>
                            <span className="mg-goal-title">
                              <span className="mg-goal-name">{goal.title}</span>
                              {paused && <small>已暂停</small>}
                            </span>
                            <span
                              className={`mg-score${!goal.assessment_available && goal.practiced_kps ? " has-info" : ""}`}
                            >
                              <small>掌握度</small>
                              <strong
                                className={
                                  goal.assessment_available || goal.practiced_kps
                                    ? ""
                                    : "is-pending"
                                }
                              >
                                {goal.assessment_available ? (
                                  <>
                                    {masteryNumber(goal.strength)}
                                    <em>%</em>
                                  </>
                                ) : goal.practiced_kps ? (
                                  <>
                                    0<em>%</em>
                                  </>
                                ) : (
                                  "未开始"
                                )}
                              </strong>
                            </span>
                          </span>
                          <span className="mg-progress" aria-hidden="true">
                            <span
                              style={{ width: `${goal.assessment_available ? goal.strength : 0}%` }}
                            />
                          </span>
                          <span className="mg-goal-meta">
                            <span>
                              已练 {goal.practiced_kps} / {goal.total_kps} 个知识点
                              {goal.review_count > 0 && <> · 待复习 {goal.review_count}</>}
                            </span>
                            <UIIcon
                              name="next"
                              className={isOpen ? "is-up" : ""}
                              width="17"
                              height="17"
                            />
                          </span>
                        </PressButton>
                        {!goal.assessment_available && goal.practiced_kps > 0 && (
                          <PendingMasteryInfo />
                        )}
                      </div>
                      {!paused && (
                        <div className="mg-opportunity">
                          <UIIcon
                            name={goal.forecast.kind === "tomorrow" ? "calendar" : "bars"}
                            width="18"
                            height="18"
                          />
                          <span>
                            {goal.daily_status === "completed" && <span>今日任务已完成 · </span>}
                            {stale ? "更新后查看本次提升机会" : forecastText(goal.forecast)}
                          </span>
                          {canAct && !prominent && (
                            <PressButton
                              type="button"
                              className="mg-inline-action"
                              disabled={!!starting}
                              onClick={() => void start(goal)}
                            >
                              {busy ? "准备中" : dailyPending ? dailyLabel : "去练习"}
                              <UIIcon name="arrow" width="16" height="16" />
                            </PressButton>
                          )}
                        </div>
                      )}
                      {isOpen && (
                        <div id={`goal-${goal.outline_id}`} className="mg-details">
                          <div className="mg-detail-head">
                            <h3>知识点状态</h3>
                            <span>{items.length} 个</span>
                          </div>
                          {items.length > 0 ? (
                            <>
                              <div className="mg-filters" aria-label="筛选知识点">
                                {(
                                  [
                                    ["all", "全部"],
                                    ["review", "待复习"],
                                    ["pending", "待验证"],
                                  ] as const
                                ).map(([key, title]) => (
                                  <PressButton
                                    type="button"
                                    key={key}
                                    aria-pressed={filter === key}
                                    onClick={() => {
                                      setFilter(key);
                                      setVisible(6);
                                    }}
                                  >
                                    {title}
                                  </PressButton>
                                ))}
                              </div>
                              <div className="mg-kps">
                                {shown.slice(0, visible).map((kp) => (
                                  <div className="mg-kp-row" key={kp.id}>
                                    <PressButton
                                      type="button"
                                      className="mg-kp"
                                      onClick={() => setSelected(kp)}
                                    >
                                      <span className="mg-kp-copy">
                                        <strong>{kp.title}</strong>
                                        <small>
                                          {kp.state === "solid"
                                            ? reviewDate(kp.next_review_at)
                                            : kp.state === "due"
                                              ? "今天复习"
                                              : "待复习"}
                                          {kp.stage === "relearning" && " · 建议补学"}
                                        </small>
                                        {!stale && kp.forecast && (
                                          <span
                                            className={
                                              kp.forecast.kind === "improve"
                                                ? "mg-kp-forecast is-improve"
                                                : "mg-kp-forecast"
                                            }
                                          >
                                            {forecastText(kp.forecast)}
                                          </span>
                                        )}
                                      </span>
                                      <span
                                        className={`mg-kp-score${kp.assessment_available ? "" : " has-info"}`}
                                      >
                                        {kp.assessment_available
                                          ? `${masteryNumber(kp.strength)}%`
                                          : "0%"}
                                      </span>
                                      <UIIcon name="next" width="15" height="15" />
                                    </PressButton>
                                    {!kp.assessment_available && <PendingMasteryInfo />}
                                  </div>
                                ))}
                              </div>
                              {shown.length === 0 && (
                                <p className="mg-empty-filter">暂无这类知识点</p>
                              )}
                              {shown.length > visible && (
                                <PressButton
                                  type="button"
                                  className="mg-show-more"
                                  onClick={() => setVisible((n) => n + 12)}
                                >
                                  查看更多 · 剩余 {shown.length - visible} 个
                                  <UIIcon name="next" width="16" height="16" />
                                </PressButton>
                              )}
                            </>
                          ) : (
                            <p className="mg-empty-filter">
                              还未开始练习，完成第一题后查看详细状态
                            </p>
                          )}
                        </div>
                      )}
                      {canAct && prominent && (
                        <div className="mg-goal-action">
                          <PressButton
                            type="button"
                            className="mg-primary"
                            disabled={!!starting}
                            onClick={() => void start(goal)}
                          >
                            {busy ? "正在准备…" : label}
                            {!busy && <UIIcon name="arrow" width="19" height="19" />}
                          </PressButton>
                        </div>
                      )}
                      {paused && <p className="mg-paused">目标已暂停，可在首页恢复后继续学习</p>}
                      {!paused && !canAct && goal.practiced_kps > 0 && (
                        <p className="mg-next-date">
                          <UIIcon name="calendar" width="14" height="14" />
                          {reviewDate(goal.next_review_at)} · 当前没有到期复习
                        </p>
                      )}
                      {!paused && !canAct && !goal.practiced_kps && (
                        <PressButton
                          type="button"
                          className="mg-show-more"
                          onClick={() => navigate("/")}
                        >
                          前往首页完善学习计划
                          <UIIcon name="arrow" width="16" height="16" />
                        </PressButton>
                      )}
                    </section>
                  );
                })}
              </div>
              <PressButton type="button" className="mg-explanation" onClick={() => setHelp(true)}>
                <span aria-hidden="true">ⓘ</span>掌握度根据各目标已练知识点计算
                <UIIcon name="next" width="14" height="14" />
              </PressButton>
              {data.retention.points.length > 0 && (
                <section className="mg-retention">
                  <PressButton
                    type="button"
                    className="mg-retention-toggle"
                    onClick={() => setRetentionOpen(!retentionOpen)}
                    aria-expanded={retentionOpen}
                    aria-controls={retentionOpen ? "mastery-retention" : undefined}
                  >
                    <span>
                      <strong>记忆保持率</strong>
                      <small>隔天独立作答的正确率 · 全部目标</small>
                    </span>
                    <b>{masteryNumber(data.retention.current ?? 0)}%</b>
                    <UIIcon
                      name="next"
                      className={retentionOpen ? "is-up" : ""}
                      width="17"
                      height="17"
                    />
                  </PressButton>
                  {retentionOpen && (
                    <div id="mastery-retention">
                      <RetentionChart points={data.retention.points} animate={false} />
                    </div>
                  )}
                </section>
              )}
              {data.milestones.length > 0 && (
                <section className="mg-milestones">
                  <h3>最近进步</h3>
                  {data.milestones.map((mile) => (
                    <p key={mile.title}>
                      <UIIcon name="check" width="17" height="17" />
                      <span>
                        <strong>{mile.title}</strong>
                        <small>{mile.desc}</small>
                      </span>
                    </p>
                  ))}
                </section>
              )}
            </>
          )}
        </>
      )}
      {selected && data && (
        <KpSheet
          kp={data.kps.find((k) => k.id === selected.id) ?? selected}
          evaluatedAt={data.overview.updated_at}
          starting={!!starting}
          forecastAvailable={!stale}
          practiceLabel={
            goals.some((g) => g.outline_id === selected.outline_id && g.daily_remaining > 0)
              ? "前往今日学习"
              : "针对练习"
          }
          practiceAllowed={
            goals.find((g) => g.outline_id === selected.outline_id)?.status === "active"
          }
          onClose={() => setSelected(null)}
          onPractice={(kp) => void start(undefined, kp)}
        />
      )}
      {help && <MasteryHelpSheet onClose={() => setHelp(false)} />}
    </div>
  );
}
