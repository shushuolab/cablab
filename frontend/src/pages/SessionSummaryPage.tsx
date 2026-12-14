import { useState, useEffect, useRef, useCallback, useMemo } from "react";
import type { FC } from "react";
import { useNavigate, useParams } from "react-router-dom";
import type { SessionDetailSummary, SummaryStatus } from "@/types/session";
import * as sessionApi from "@/services/session";
import type { AppError } from "@/services/api";
import { useToastStore } from "@/stores/toast";
import LessonReservationSheet from "@/components/LessonReservationSheet";
import AudioMotif from "@/components/lesson/AudioMotif";
import UIIcon from "@/components/ui/UIIcon";
import MarkdownText from "@/components/MarkdownText";
import PageHeader from "@/components/PageHeader";
import AIGeneratedNotice from "@/components/common/AIGeneratedNotice";
import Spinner from "@/components/Spinner";
import Confetti from "@/components/Confetti";
import PressButton from "@/components/ui/PressButton";
import BottomSheet from "@/components/ui/BottomSheet";
import StateView from "@/components/ui/StateView";
import { isFirstRun, markRun } from "@/utils/firstRun";
import { onBackPress } from "@/utils/backIntercept";
import { parseSummarySlots } from "@/utils/summarySlots";
import { readCache, writeCache, pruneCacheNamespace } from "@/utils/localCache";

// --- 终态小结缓存 ---
// session 完结且 AI 小结 ready 后, 整个载荷在后端即冻结 (generate 端点对 ready
// 直接原样返回, 仅 failed 后用户点重试才会重建), 答题统计也不再变化。
// 按 sessionId 缓存终态载荷: 重进本页首帧直接渲染, 零请求, 无骨架屏闪烁。
const SUMMARY_CACHE_NS = "session_summary";
const SUMMARY_CACHE_VERSION = 3;
const SUMMARY_CACHE_RETENTION_DAYS = 30;

function readSummaryCache(sessionId: string): SessionDetailSummary | null {
  const cached = readCache<SessionDetailSummary>(
    SUMMARY_CACHE_NS,
    sessionId,
    SUMMARY_CACHE_VERSION,
  );
  // 只信 ready 且有内容的完整终态载荷
  return cached &&
    "outline_id" in cached &&
    cached.summary_status === "ready" &&
    cached.summary_content
    ? cached
    : null;
}

// --- 页面 ---

const SessionSummaryPage: FC = () => {
  const { sessionId } = useParams<{ sessionId: string }>();
  const navigate = useNavigate();

  // 缓存命中时首帧即为终态 (useState 惰性初始化, 同步读 localStorage),
  // 骨架屏一帧都不会出现; 未命中则维持原有的请求 + 轮询流程。
  const [initialCache] = useState(() => (sessionId ? readSummaryCache(sessionId) : null));
  const [detail, setDetail] = useState<SessionDetailSummary | null>(initialCache);
  const [summaryStatus, setSummaryStatus] = useState<SummaryStatus>(
    initialCache ? "ready" : "pending",
  );
  const [summaryContent, setSummaryContent] = useState<string | null>(
    initialCache?.summary_content ?? null,
  );
  const [initialLoaded, setInitialLoaded] = useState(initialCache !== null);
  // 预约巩固课堂弹层 (知识点由后端 AI 依据本次学习情况自动挑选)
  const [lessonSheetOpen, setLessonSheetOpen] = useState(false);
  const [retestHelpOpen, setRetestHelpOpen] = useState(false);
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [continuing, setContinuing] = useState(false);
  const continuingRef = useRef(false);
  const summaryTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // sessionId 变化时在渲染期重置为新会话的初始状态 (React 官方的 prop 变化调整
  // 模式)。当前该路由只有全新挂载的入口, 此为防御未来页内跳转到另一份小结。
  const [hydratedSessionId, setHydratedSessionId] = useState(sessionId);
  if (hydratedSessionId !== sessionId) {
    setHydratedSessionId(sessionId);
    const cached = sessionId ? readSummaryCache(sessionId) : null;
    setDetail(cached);
    setSummaryStatus(cached ? "ready" : "pending");
    setSummaryContent(cached?.summary_content ?? null);
    setInitialLoaded(cached !== null);
  }

  // 新版小结为 JSON 槽位字符串; null = 旧版 Markdown, 走 MarkdownText 兜底
  const slots = useMemo(() => parseSummarySlots(summaryContent), [summaryContent]);

  const knowledgePointCount = useMemo(
    () => new Set(detail?.question_details.map((question) => question.kp_title)).size,
    [detail],
  );

  // Poll the standalone status endpoint until the AI summary is ready/failed
  const startPolling = useCallback(() => {
    if (!sessionId) return;
    const poll = async () => {
      try {
        const result = await sessionApi.pollSummaryStatus(sessionId);
        setSummaryStatus(result.status);
        if (result.status === "ready") {
          setSummaryContent(result.content);
          return;
        }
        if (result.status === "failed") return;
      } catch {
        /* ignore */
      }
      summaryTimerRef.current = setTimeout(poll, 2000);
    };
    poll();
  }, [sessionId]);

  useEffect(() => {
    if (!sessionId) return;
    // 终态已由惰性初始化/渲染期重置同步水合, 缓存命中则零请求零轮询。
    if (readSummaryCache(sessionId)) return;
    let cancelled = false;

    // One request returns both the stats and the AI summary status/content:
    // ready -> content comes along; otherwise poll the status endpoint.
    sessionApi
      .getSessionDetailSummary(sessionId)
      .then((d) => {
        if (cancelled) return;
        setInitialLoaded(true);
        setDetail(d);
        setSummaryStatus(d.summary_status);
        if (d.summary_status === "ready") {
          setSummaryContent(d.summary_content);
        } else if (d.summary_status !== "failed") {
          startPolling();
        }
      })
      .catch(() => {
        if (!cancelled) setInitialLoaded(true);
      });

    return () => {
      cancelled = true;
      if (summaryTimerRef.current) clearTimeout(summaryTimerRef.current);
    };
  }, [sessionId, startPolling, loadAttempt]);

  // 小结到达 ready 终态时落缓存 — 覆盖初次加载 / 轮询完成 / 失败重试后再生成
  // 三条路径; 顺带修剪本命名空间的过期条目 (重访会刷新时间戳, 旧小结自动清理)。
  useEffect(() => {
    if (!sessionId || !detail || summaryStatus !== "ready" || !summaryContent) return;
    writeCache(SUMMARY_CACHE_NS, sessionId, SUMMARY_CACHE_VERSION, {
      ...detail,
      summary_status: "ready",
      summary_content: summaryContent,
    });
    pruneCacheNamespace(SUMMARY_CACHE_NS, SUMMARY_CACHE_RETENTION_DAYS);
  }, [sessionId, detail, summaryStatus, summaryContent]);

  const isReview = detail?.session_type === "review";

  // --- 里程碑庆祝 ---
  // 彩带只留给会话级成就 (正确率 >=80% 且答满 3 题), 逐题的即时反馈由判定
  // 色 wash + 触觉承担; 每份小结每台设备只庆祝一次 (重访缓存页不再放)。
  const [celebrate, setCelebrate] = useState(false);
  useEffect(() => {
    if (!detail || !sessionId) return;
    if (detail.correct_rate < 80 || detail.total_answered < 3) return;
    const key = `feature:summary-celebrated-${sessionId}`;
    if (!isFirstRun(key)) return;
    markRun(key);
    const t = setTimeout(() => setCelebrate(true), 400);
    return () => clearTimeout(t);
  }, [detail, sessionId]);

  const handleBack = () => {
    if (summaryTimerRef.current) clearTimeout(summaryTimerRef.current);
    navigate(isReview ? "/mastery" : "/");
  };

  // 清欠小结: 手势返回回掌握页(覆盖 AndroidBackHandler 的 /learn/summary/ → / 默认)
  useEffect(() => {
    if (!isReview) return;
    return onBackPress(() => {
      navigate("/mastery");
      return true;
    });
  }, [isReview, navigate]);

  const handleContinueReview = async () => {
    if (continuingRef.current) return;
    continuingRef.current = true;
    setContinuing(true);
    try {
      const s = await sessionApi.createReviewSession();
      navigate(`/learn?session_id=${s.id}`);
    } catch (e) {
      const status = (e as AppError).status;
      useToastStore.getState().showToast(status === 409 ? "都已经复习完了" : String(e));
      if (sessionId) {
        sessionApi
          .getSessionDetailSummary(sessionId)
          .then(setDetail)
          .catch(() => {});
      }
    } finally {
      continuingRef.current = false;
      setContinuing(false);
    }
  };

  const handleRetry = async () => {
    if (!sessionId) return;
    if (summaryTimerRef.current) clearTimeout(summaryTimerRef.current);
    setSummaryStatus("pending");
    setSummaryContent(null);
    try {
      await sessionApi.generateSummary(sessionId);
    } catch {
      /* ignore */
    }
    startPolling();
  };

  // Missing timings are unknown, not zero-second answers.
  const durations =
    detail?.question_details.flatMap((q) =>
      q.answer_duration_seconds != null ? [q.answer_duration_seconds] : [],
    ) ?? [];
  const averageSeconds = durations.length
    ? Math.round(durations.reduce((sum, seconds) => sum + seconds, 0) / durations.length)
    : null;
  const durationValue =
    averageSeconds == null
      ? "—"
      : averageSeconds < 60
        ? averageSeconds
        : Math.floor(averageSeconds / 60);
  const durationUnit = averageSeconds == null ? "" : averageSeconds < 60 ? "秒" : "分";
  const durationRemainder =
    averageSeconds != null && averageSeconds >= 60 && averageSeconds % 60
      ? `${averageSeconds % 60}秒`
      : "";
  const retestCount =
    detail?.question_details.filter((q) => q.learning_result?.eligible_retest).length ?? 0;
  const aiReady = summaryStatus === "ready" && !!summaryContent;
  const summaryPending = summaryStatus === "pending" || summaryStatus === "generating";
  const hasMoreReview = isReview && (detail?.review_pool_remaining ?? 0) > 0;
  const goHistory = () => navigate(`/history?session_id=${sessionId}`);

  return (
    <div className="page session-summary-page">
      {celebrate && <Confetti />}
      <PageHeader title={isReview ? "复习小结" : "学习小结"} onBack={handleBack} />

      {initialLoaded && !detail ? (
        <StateView
          error
          title="暂时无法加载小结"
          message="请检查网络后重试"
          action={
            <PressButton
              className="ss-text-button"
              onClick={() => {
                setInitialLoaded(false);
                setLoadAttempt((attempt) => attempt + 1);
              }}
            >
              重新加载
            </PressButton>
          }
        />
      ) : (
        <>
          <section
            className="ss-overview"
            aria-label="学习评价"
            aria-busy={!detail || summaryPending}
          >
            <p className="ss-eyebrow">
              {isReview ? "本次复习" : "本次学习"}
              {detail && knowledgePointCount > 0 && ` · ${knowledgePointCount} 个知识点`}
            </p>
            {!detail ? (
              <div className="ss-heading-skeleton" aria-label="正在加载小结">
                <span className="ss-skeleton" />
                <span className="ss-skeleton" />
              </div>
            ) : (
              <h2 className="ss-headline">
                {aiReady && slots
                  ? slots.overall.split(/(?<=[，。；！？])/u).map((phrase, index) => (
                      <span className="ss-headline-phrase" key={index}>
                        {phrase}
                      </span>
                    ))
                  : detail.total_answered
                    ? "本次学习已完成"
                    : "本次暂无答题记录"}
              </h2>
            )}
            {aiReady && (
              <div className="ss-evaluation">
                <AIGeneratedNotice className="ss-ai-label" />
                {slots ? (
                  slots.highlight && <p>{slots.highlight}</p>
                ) : (
                  <MarkdownText content={summaryContent!} />
                )}
              </div>
            )}
            {detail && summaryPending && (
              <div className="ss-ai-status" role="status">
                <Spinner />
                <span>正在生成学习评价…</span>
              </div>
            )}
            {detail && summaryStatus === "failed" && (
              <div className="ss-ai-status" role="status">
                <span>学习评价暂不可用</span>
                <PressButton className="ss-text-button" onClick={handleRetry}>
                  重试
                </PressButton>
              </div>
            )}
          </section>

          <div className="ss-stats" aria-label="本次答题统计" aria-busy={!detail}>
            {detail ? (
              <>
                <div className="ss-stat">
                  <div className="ss-stat-value">
                    {detail.total_answered}
                    <small>题</small>
                  </div>
                  <div className="ss-stat-label">已答题数</div>
                </div>
                <div className="ss-stat">
                  <div className="ss-stat-value">
                    {detail.total_answered ? detail.correct_rate : "—"}
                    {detail.total_answered > 0 && <small>%</small>}
                  </div>
                  <div className="ss-stat-label">正确率</div>
                </div>
                <div className="ss-stat">
                  <div className="ss-stat-value">
                    {durationValue}
                    <small>
                      {durationUnit}
                      {durationRemainder}
                    </small>
                  </div>
                  <div className="ss-stat-label">平均用时</div>
                </div>
              </>
            ) : (
              [0, 1, 2].map((i) => (
                <div className="ss-stat" key={i}>
                  <span className="ss-skeleton ss-stat-skeleton" />
                  <span className="ss-skeleton ss-label-skeleton" />
                </div>
              ))
            )}
          </div>

          {detail && (
            <div className="ss-answer-meta">
              <div className="ss-retest">
                <span>
                  独立复测 <strong>{retestCount}</strong> 次
                </span>
                <PressButton
                  className="ss-help-button"
                  aria-label="独立复测说明"
                  onClick={() => setRetestHelpOpen(true)}
                >
                  ?
                </PressButton>
              </div>
              <PressButton className="ss-text-button" onClick={goHistory}>
                答题历史
                <UIIcon name="next" width="16" height="16" />
              </PressButton>
            </div>
          )}
          {!!detail?.unanswered_count && (
            <p className="ss-unanswered">
              本次 {detail.unanswered_count} 题未答，未计入正确率和掌握度评估。
            </p>
          )}

          {detail && ((aiReady && slots?.suggestion) || !isReview) && (
            <section className="ss-recommendation">
              {aiReady && slots?.suggestion && (
                <>
                  <h3>巩固建议</h3>
                  <p>{slots.suggestion}</p>
                </>
              )}
              {!isReview && (
                <PressButton className="ss-lesson-link" onClick={() => setLessonSheetOpen(true)}>
                  <AudioMotif variant="wave" compact />
                  <span>预约巩固课堂</span>
                  <UIIcon name="next" width="16" height="16" />
                </PressButton>
              )}
              {!isReview && !(aiReady && slots?.suggestion) && (
                <p className="ss-lesson-note">围绕本次学习情况，听一堂轻松一课</p>
              )}
            </section>
          )}
        </>
      )}

      {detail?.outline_id && (
        <footer className="ss-footer">
          <PressButton
            className="ss-goal-link"
            onClick={() => navigate(`/outlines/${detail.outline_id}/guided`)}
          >
            调整目标
            <UIIcon name="next" width="18" height="18" />
          </PressButton>
        </footer>
      )}
      {hasMoreReview && (
        <footer className="ss-footer">
          <PressButton className="ss-primary" onClick={handleContinueReview} disabled={continuing}>
            {continuing ? "正在准备…" : `继续复习（${detail?.review_pool_remaining} 个）`}
          </PressButton>
        </footer>
      )}

      {retestHelpOpen && (
        <BottomSheet
          title="独立复测"
          className="ss-help-sheet"
          onClose={() => setRetestHelpOpen(false)}
        >
          <p>
            学习后的下一自然日起，不借助提示完成的复测作答。这里统计本次学习中的复测次数，答对和答错都会计入。
          </p>
          <p>同一天反复练习、查看知识卡或听课有助于学习，但不计入独立复测。</p>
        </BottomSheet>
      )}

      {lessonSheetOpen && sessionId && (
        <LessonReservationSheet
          source={{ kind: "session", sessionId }}
          onCreated={() => setLessonSheetOpen(false)}
          onClose={() => setLessonSheetOpen(false)}
        />
      )}
    </div>
  );
};

export default SessionSummaryPage;
