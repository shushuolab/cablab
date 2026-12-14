import GuideHint from "@/components/onboarding/GuideHint";
import { completeGuide } from "@/stores/onboarding";
/**
 * Easy Lesson Player page — 渐进式音频播放 + 渐进式文稿展示。
 *
 * 音频播放由全局 store（src/stores/lessonPlayer.ts）持有：
 * 退出本页面不会中断播放，再次进入时从当前位置无缝续播。
 *
 * 支持两种模式:
 * 1. 完整音频: 从 IndexedDB 缓存或一次性下载 (status=ready)
 * 2. 流式音频: Range GET + 轮询 (status=preparing, sections_finalized >= 1)
 *
 * 文稿随着节的定稿逐步展示，底部显示"正在生成..."动画。
 */

import { useState, useEffect, useCallback, useMemo, useRef, type FC } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import PressButton from "@/components/ui/PressButton";
import LessonVisualPlayer from "@/components/lesson/LessonVisualPlayer";
import LessonChatSheet from "@/components/lesson/LessonChatSheet";
import LessonStopButton from "@/components/lesson/LessonStopButton";
import { AppError } from "@/services/api";
import { getLessonDetail } from "@/services/easyLesson";
import type { LessonDetail } from "@/services/easyLesson";
import { useToastStore } from "@/stores/toast";
import { getPlayerTime, useLessonPlayerStore } from "@/stores/lessonPlayer";
import { markLessonOpened } from "@/utils/lessonSeen";
import { usePressFeedback } from "@/hooks/usePressFeedback";
import LessonSpeedPopover from "@/components/LessonSpeedPopover";
import PageHeader from "@/components/PageHeader";
import { getReadingRect, playedCharacterCount } from "@/utils/speechTimeline";

function formatTime(seconds: number): string {
  if (!isFinite(seconds) || seconds < 0) return "0:00";
  const mins = Math.floor(seconds / 60);
  const secs = Math.floor(seconds % 60);
  return `${mins}:${secs.toString().padStart(2, "0")}`;
}

/** 文稿轮询间隔 (ms) */
const SCRIPT_POLL_INTERVAL = 3000;
/** 平滑滚动期间屏蔽 scroll 事件误判为用户操作的窗口 (ms) */
const PROGRAMMATIC_SCROLL_WINDOW_MS = 800;

const EasyLessonPlayer: FC = () => {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const { lessonId } = useParams<{ lessonId: string }>();
  const playPress = usePressFeedback();
  const returnPress = usePressFeedback();
  const speedPress = usePressFeedback();
  const [speedOpen, setSpeedOpen] = useState(false);
  const [chatOpen, setChatOpen] = useState(false);
  const speedAnchor = useRef<HTMLButtonElement | null>(null);
  const showToast = useToastStore((s) => s.showToast);

  const [lesson, setLesson] = useState<LessonDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const illustrated = lesson?.presentation_mode === "illustrated";

  // Legacy transcript links now open the illustrated player itself.
  useEffect(() => {
    if (!illustrated || searchParams.get("view") !== "original") return;
    setSearchParams(
      (params) => {
        const next = new URLSearchParams(params);
        next.delete("view");
        return next;
      },
      { replace: true },
    );
  }, [illustrated, searchParams, setSearchParams]);

  // 音频状态全部来自全局 store，退出页面不打断播放
  const isPlaying = useLessonPlayerStore((s) => s.isPlaying);
  const playbackRate = useLessonPlayerStore((s) => s.playbackRate);
  const setPlaybackRate = useLessonPlayerStore((s) => s.setPlaybackRate);
  const currentTime = useLessonPlayerStore((s) => s.currentTime);
  const duration = useLessonPlayerStore((s) => s.duration);
  const audioLoaded = useLessonPlayerStore((s) => s.audioLoaded);
  const audioLoading = useLessonPlayerStore((s) => s.audioLoading);
  const audioError = useLessonPlayerStore((s) => s.audioError);
  const isStreaming = useLessonPlayerStore((s) => s.isStreaming);
  const togglePlayPause = useLessonPlayerStore((s) => s.togglePlayPause);
  const seek = useLessonPlayerStore((s) => s.seek);
  // 播放时间轴 (句级时间戳): null = 旧课堂/未加载, 回落静态文稿
  const timeline = useLessonPlayerStore((s) => s.timeline);

  // --- 当前播放位置定位: 活跃 beat + 其内活跃句 ---
  // 高亮是 currentTime 的纯函数: seek/续听/重听/流式增量全部天然正确。
  // 落在 jingle 等间隙时 (currentTime 超过活跃 beat 的 end) 不 highlight。
  const { activeBeatIdx, activeSentIdx, withinActiveBeat } = useMemo(() => {
    const none = { activeBeatIdx: -1, activeSentIdx: -1, withinActiveBeat: false };
    if (!timeline || timeline.length === 0) return none;
    let bi = -1;
    for (let i = timeline.length - 1; i >= 0; i--) {
      const b = timeline[i];
      if (b && b.start <= currentTime + 0.001) {
        bi = i;
        break;
      }
    }
    if (bi < 0) return none;
    const beat = timeline[bi];
    if (!beat) return none;
    if (currentTime > beat.end + 0.05)
      return { activeBeatIdx: bi, activeSentIdx: -1, withinActiveBeat: false };
    let si = -1;
    for (let i = beat.sentences.length - 1; i >= 0; i--) {
      const sent = beat.sentences[i];
      if (sent && sent.start <= currentTime + 0.001) {
        si = i;
        break;
      }
    }
    return { activeBeatIdx: bi, activeSentIdx: si, withinActiveBeat: true };
  }, [timeline, currentTime]);

  // --- 跟随模式 + "回到当前播放" ---
  // 默认跟随: 激活句变化时平滑滚动居中。用户手动滚动即脱离跟随
  // (可自由往前读, 不会被拽回); 当前句滑出视野时浮现回位按钮;
  // 手动滚回当前句可见 或 点按钮 都恢复跟随。seek/续听不改变跟随态。
  const scriptRef = useRef<HTMLDivElement | null>(null);
  const activeElRef = useRef<HTMLElement | null>(null);
  const readingMarkerRef = useRef<HTMLDivElement | null>(null);
  const scrollTimerRef = useRef<number | undefined>(undefined);
  const programmaticScroll = useRef(false);
  const followingRef = useRef(true);
  const readingGestureRef = useRef(false);
  const readingMovedRef = useRef(false);
  const detachedOutsideRef = useRef(false);
  const [backBtn, setBackBtn] = useState<{ dir: "up" | "down" } | null>(null);

  const updateBackBtn = useCallback(() => {
    const c = scriptRef.current;
    const el = activeElRef.current;
    if (!c || !el) {
      setBackBtn(null);
      return;
    }
    const cr = c.getBoundingClientRect();
    const er = getReadingRect(el);
    const visible = er.top >= cr.top - 4 && er.bottom <= cr.bottom + 4;
    if (visible) {
      // 手动滚回播放头可见 = 想继续跟随, 零操作恢复
      if (!readingGestureRef.current && detachedOutsideRef.current) {
        followingRef.current = true;
        detachedOutsideRef.current = false;
      }
      setBackBtn(null);
      return;
    }
    detachedOutsideRef.current = true;
    // 跟随中 (滚动动画途中等) 不弹按钮
    if (followingRef.current) return;
    setBackBtn({ dir: er.top < cr.top ? "up" : "down" });
  }, []);

  const handleScriptScroll = useCallback(() => {
    if (programmaticScroll.current) return;
    followingRef.current = false;
    readingMovedRef.current = true;
    updateBackBtn();
  }, [updateBackBtn]);

  const updateReadingMarker = useCallback(() => {
    const marker = readingMarkerRef.current;
    const el = activeElRef.current;
    const c = scriptRef.current;
    if (!marker || !el || !c) return;
    const cr = c.getBoundingClientRect();
    const r = getReadingRect(el);
    marker.style.top = `${r.top - cr.top}px`;
    marker.style.height = `${r.height}px`;
    marker.style.opacity = r.top >= cr.top && r.bottom <= cr.bottom ? "1" : "0";
  }, []);

  const scrollToActive = useCallback(() => {
    const el = activeElRef.current;
    const c = scriptRef.current;
    if (!el || !c) return;
    const r = getReadingRect(el);
    const cr = c.getBoundingClientRect();
    programmaticScroll.current = true;
    window.clearTimeout(scrollTimerRef.current);
    c.scrollTo({
      top: c.scrollTop + r.top - cr.top - c.clientHeight * 0.3,
      behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches
        ? "instant"
        : "smooth",
    });
    scrollTimerRef.current = window.setTimeout(() => {
      programmaticScroll.current = false;
    }, PROGRAMMATIC_SCROLL_WINDOW_MS);
  }, []);

  const handleReadingIntent = useCallback(() => {
    window.clearTimeout(scrollTimerRef.current);
    programmaticScroll.current = false;
    followingRef.current = false;
    detachedOutsideRef.current = false;
  }, []);

  useEffect(() => () => window.clearTimeout(scrollTimerRef.current), []);

  useEffect(() => {
    if (isPlaying) return;
    updateReadingMarker();
    if (followingRef.current) scrollToActive();
    else updateBackBtn();
  }, [currentTime, isPlaying, scrollToActive, updateBackBtn, updateReadingMarker]);

  useEffect(() => {
    const c = scriptRef.current;
    if (!c) return;
    const observer = new ResizeObserver(() => {
      updateReadingMarker();
      if (followingRef.current) scrollToActive();
      else updateBackBtn();
    });
    observer.observe(c);
    return () => observer.disconnect();
  }, [loading, scrollToActive, updateBackBtn, updateReadingMarker]);

  const handleBackToLive = useCallback(() => {
    followingRef.current = true;
    detachedOutsideRef.current = false;
    setBackBtn(null);
    scrollToActive();
  }, [scrollToActive]);

  useEffect(() => {
    if (!withinActiveBeat) {
      activeElRef.current = null;
      return;
    }
    updateReadingMarker();
    if (followingRef.current) scrollToActive();
    else updateBackBtn(); // 脱离跟随: 刷新按钮方向/可见性
  }, [
    activeBeatIdx,
    activeSentIdx,
    withinActiveBeat,
    scrollToActive,
    updateBackBtn,
    updateReadingMarker,
  ]);

  // --- 当前句匀速推进 (卡拉OK fill, 黑色推进) ---
  // rAF 直读 audio.currentTime, 按句级 [start, end] 与字数线性移动当前句内
  // 黑/浅灰分割点 (直接改两个子 span 的 textContent, 不经 React 重渲染)。
  // 规则天然成立:
  //   - 动画推完而音频未结束: clamp 到全黑停住, 等下一句;
  //   - 下一句已开始而动画未推完: 该句 end<=t 归入"已播"整句变黑 (追上);
  //   - 暂停冻结、续播继续; seek 任意跳自洽。
  useEffect(() => {
    if (illustrated || !isPlaying || !timeline) return;
    let raf = 0;
    let lastK = -1;
    let lastEl: HTMLElement | null = null;
    const tick = () => {
      raf = requestAnimationFrame(tick);
      const el = activeElRef.current;
      const t = getPlayerTime();
      if (!el || t == null) return;
      if (el !== lastEl) {
        lastEl = el;
        lastK = -1;
      }
      const start = parseFloat(el.dataset.start ?? "");
      const end = parseFloat(el.dataset.end ?? "");
      const full = el.dataset.text ?? "";
      const fill = el.querySelector<HTMLElement>(".sent-fill");
      const rest = el.querySelector<HTMLElement>(".sent-rest");
      if (!fill || !rest) return;
      const k = playedCharacterCount(full, start, end, t);
      if (k !== lastK) {
        lastK = k;
        fill.textContent = full.slice(0, k);
        rest.textContent = full.slice(k);
        updateReadingMarker();
        const c = scriptRef.current;
        if (c && followingRef.current && !programmaticScroll.current) {
          const cr = c.getBoundingClientRect();
          const r = getReadingRect(el);
          if (r.bottom > cr.top + c.clientHeight * 0.65 || r.top < cr.top) scrollToActive();
        } else if (!followingRef.current) updateBackBtn();
      }
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [
    illustrated,
    isPlaying,
    timeline,
    activeBeatIdx,
    activeSentIdx,
    scrollToActive,
    updateBackBtn,
    updateReadingMarker,
  ]);

  // 加载课堂详情并启动/恢复播放。
  // 注意：卸载时不做任何音频清理 —— 播放会话由全局 store 持有，
  // 离开本页面后音频继续播放。
  useEffect(() => {
    if (!lessonId) return;
    let cancelled = false;

    // NEW 徽标"点进去即消失": 设备级标记, 与详情加载成败、后端听完状态无关
    markLessonOpened(lessonId);

    const load = async () => {
      try {
        // 第一步: 加载文稿详情
        const detail = await getLessonDetail(lessonId);
        if (cancelled) return;
        setLesson(detail);
        setLoading(false);

        // 启动播放（若该课堂已有活动会话则无缝续播）。
        // "听完"由播放器的覆盖率追踪判定后上报 (/complete), 打开页面不再打点。
        if (
          detail.status !== "stopping" &&
          (detail.presentation_mode !== "illustrated" || detail.visual_status === "ready")
        )
          useLessonPlayerStore.getState().playLesson(lessonId, detail);
      } catch (err) {
        console.error("Failed to load lesson:", err);
        if (!cancelled) {
          if (err instanceof AppError && err.status === 404) {
            if (useLessonPlayerStore.getState().lessonId === lessonId)
              useLessonPlayerStore.getState().stop();
            showToast("课堂已移除");
            navigate("/scenes/lessons", { replace: true });
            return;
          }
          showToast("加载课堂失败");
          setLoading(false);
        }
      }
    };

    load();

    return () => {
      cancelled = true;
    };
  }, [lessonId, showToast, navigate]);

  // 文稿轮询（preparing 状态下定期拉取最新文稿）
  useEffect(() => {
    if (!lessonId || !["preparing", "stopping"].includes(lesson?.status ?? "")) return;
    let alive = true;
    const interval = setInterval(async () => {
      try {
        const fresh = await getLessonDetail(lessonId);
        if (fresh && alive) {
          setLesson(fresh);
          if (fresh.status === "stopping" && useLessonPlayerStore.getState().lessonId === lessonId)
            useLessonPlayerStore.getState().stop();
          if (fresh.status === "failed") {
            useLessonPlayerStore.getState().notifyLessonFailed();
          }
        }
      } catch (error) {
        if (alive && error instanceof AppError && error.status === 404) {
          if (useLessonPlayerStore.getState().lessonId === lessonId)
            useLessonPlayerStore.getState().stop();
          showToast("课堂已移除");
          navigate("/scenes/lessons", { replace: true });
        }
      }
    }, SCRIPT_POLL_INTERVAL);

    return () => {
      alive = false;
      clearInterval(interval);
    };
  }, [lessonId, lesson?.status, showToast, navigate]);

  const handleSeek = useCallback(
    (e: React.ChangeEvent<HTMLInputElement>) => {
      seek(parseFloat(e.target.value));
    },
    [seek],
  );

  // 返回: 优先原路返回上一页(通常是轻松一课列表, 或点悬浮球进来时的页面),
  // 无应用内历史时兜底回到轻松一课列表, 而不是场景根页。
  const handleBack = useCallback(() => {
    if ((window.history.state?.idx ?? 0) > 0) {
      navigate(-1);
    } else {
      navigate("/scenes/lessons");
    }
  }, [navigate]);

  const progressPercent = duration > 0 ? (currentTime / duration) * 100 : 0;
  const isPreparing = lesson?.status === "preparing";

  if (loading) {
    return (
      <div className="page lesson-player">
        {lessonId && (
          <LessonChatSheet
            key={lessonId}
            lessonId={lessonId}
            open={chatOpen}
            onClose={() => setChatOpen(false)}
            quote={
              withinActiveBeat
                ? (timeline?.[activeBeatIdx]?.sentences[activeSentIdx]?.text ??
                  timeline?.[activeBeatIdx]?.text ??
                  "")
                : ""
            }
          />
        )}
        <div className="lesson-player-loading">
          <div className="lesson-player-loading-spinner" />
          <p>加载课堂中...</p>
        </div>
      </div>
    );
  }

  if (!lesson) {
    return (
      <div className="page lesson-player">
        {lessonId && (
          <LessonChatSheet
            key={lessonId}
            lessonId={lessonId}
            open={chatOpen}
            onClose={() => setChatOpen(false)}
            quote={
              withinActiveBeat
                ? (timeline?.[activeBeatIdx]?.sentences[activeSentIdx]?.text ??
                  timeline?.[activeBeatIdx]?.text ??
                  "")
                : ""
            }
          />
        )}
        <div className="lesson-player-error">
          <p>课堂加载失败</p>
          <button type="button" className="btn-primary" onClick={handleBack}>
            返回轻松一课
          </button>
        </div>
      </div>
    );
  }

  if (illustrated)
    return <LessonVisualPlayer key={lesson.id} lesson={lesson} active onBack={handleBack} />;

  return (
    <div className="page lesson-player">
      {lessonId && (
        <LessonChatSheet
          key={lessonId}
          lessonId={lessonId}
          open={chatOpen}
          onClose={() => setChatOpen(false)}
          quote={
            withinActiveBeat
              ? (timeline?.[activeBeatIdx]?.sentences[activeSentIdx]?.text ??
                timeline?.[activeBeatIdx]?.text ??
                "")
              : ""
          }
        />
      )}
      {speedOpen && (
        <LessonSpeedPopover
          anchor={speedAnchor}
          value={playbackRate}
          onClose={() => setSpeedOpen(false)}
          onSelect={(rate) => {
            setPlaybackRate(rate);
            completeGuide("player");
            setSpeedOpen(false);
          }}
        />
      )}
      <PageHeader title="轻松一课" onBack={handleBack} />
      {lessonId && ["preparing", "stopping"].includes(lesson.status) && (
        <LessonStopButton
          lessonId={lessonId}
          onStopped={() => navigate("/scenes/lessons", { replace: true })}
        />
      )}

      <div className="lesson-player-heading">
        <p className="lesson-player-domain">{lesson.outline_domain}</p>
        <h2 className="lesson-player-title">
          {lesson.kp_titles?.length ? lesson.kp_titles.join("、") : lesson.kp_title}
        </h2>
      </div>

      <section className="lesson-player-controls" aria-label="音频播放">
        <div className="lesson-player-now">
          <div className="lesson-player-status">
            <span
              className={`lesson-player-wave${isPlaying && !audioLoading ? " is-playing" : ""}`}
              aria-hidden="true"
            >
              <i />
              <i />
              <i />
              <i />
              <i />
            </span>
            <span>
              {audioError
                ? "播放失败"
                : audioLoading
                  ? "加载音频中"
                  : isStreaming
                    ? "边听边生成"
                    : isPlaying
                      ? "播放中"
                      : "已暂停"}
            </span>
          </div>
          <div className="lesson-player-clock">
            <strong>{formatTime(currentTime)}</strong>
            {!isStreaming && duration > 0 && <span>/ {formatTime(duration)}</span>}
          </div>
        </div>

        <div className="lesson-player-actions" data-guide="player-tools">
          <button
            type="button"
            className="lesson-speed-trigger"
            ref={speedAnchor}
            {...speedPress.props}
            aria-label={`播放倍速，当前 ${playbackRate} 倍`}
            aria-haspopup="dialog"
            aria-expanded={speedOpen}
            onClick={(event) => {
              if (!speedPress.shouldCancel(event)) setSpeedOpen(true);
            }}
          >
            {playbackRate}×
          </button>
          <button
            type="button"
            className="lesson-play-button"
            {...playPress.props}
            aria-label={audioError ? "重试播放" : isPlaying ? "暂停" : "播放"}
            aria-busy={audioLoading}
            onClick={(event) => {
              if (playPress.shouldCancel(event)) return;
              if (audioError && lessonId) {
                useLessonPlayerStore.getState().playLesson(lessonId, lesson);
              } else {
                void togglePlayPause();
              }
            }}
            disabled={!audioLoaded && !audioError}
          >
            {audioLoading ? (
              <div className="lesson-play-button-spinner" />
            ) : audioError ? (
              <svg
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                width="28"
                height="28"
                aria-hidden="true"
              >
                <path d="M20 7v5h-5M4 17v-5h5" />
                <path d="M6.1 7a7 7 0 0 1 11.6-1L20 9M4 15l2.3 3A7 7 0 0 0 17.9 17" />
              </svg>
            ) : isPlaying ? (
              <svg
                viewBox="0 0 24 24"
                fill="currentColor"
                width="30"
                height="30"
                aria-hidden="true"
              >
                <rect x="5" y="4" width="5" height="16" rx="2" />
                <rect x="14" y="4" width="5" height="16" rx="2" />
              </svg>
            ) : (
              <svg
                viewBox="0 0 24 24"
                fill="currentColor"
                width="30"
                height="30"
                aria-hidden="true"
              >
                <path d="M8 5.14v14.72a1 1 0 0 0 1.5.86l11.25-7.36a1 1 0 0 0 0-1.72L9.5 4.28A1 1 0 0 0 8 5.14Z" />
              </svg>
            )}
          </button>
        </div>

        {!isStreaming ? (
          <div className="lesson-progress-bar">
            <input
              type="range"
              aria-label="播放进度"
              className="lesson-progress-input"
              min={0}
              max={duration || 0}
              step={0.1}
              value={currentTime}
              disabled={!audioLoaded || duration <= 0}
              onChange={handleSeek}
              style={{ "--progress": `${progressPercent}%` } as React.CSSProperties}
            />
          </div>
        ) : (
          <p className="lesson-player-streaming">后续内容正在生成</p>
        )}
        {audioError && (
          <p className="lesson-player-audio-error" role="status">
            音频加载失败，请点重试
          </p>
        )}
      </section>

      <GuideHint
        id="player"
        title="收听与阅读"
        target='[data-guide="player-tools"]'
        enabled={
          !chatOpen && !speedOpen && !isPlaying && audioLoaded && !audioLoading && !audioError
        }
      >
        可以调整播放倍速，也可以阅读下方文稿。
      </GuideHint>

      {/* Script Text — 有时间轴: 两态进度 + 跟随滚动 + 回位按钮; 无时间轴: 静态文稿回落 */}
      <div className="lesson-transcript-heading">
        <h3>同步文稿</h3>
        <span>内容由AI生成</span>
      </div>
      <div className="lesson-script-wrap">
        <div
          className="lesson-reading-marker"
          ref={readingMarkerRef}
          aria-hidden="true"
          style={{ display: withinActiveBeat ? undefined : "none" }}
        />
        <div
          className="lesson-script"
          ref={scriptRef}
          onTouchStart={() => {
            readingGestureRef.current = true;
            readingMovedRef.current = false;
            handleReadingIntent();
          }}
          onTouchEnd={() => {
            readingGestureRef.current = false;
            if (!readingMovedRef.current && !backBtn) followingRef.current = true;
            updateBackBtn();
          }}
          onTouchCancel={() => {
            readingGestureRef.current = false;
            updateBackBtn();
          }}
          onWheel={handleReadingIntent}
          onScroll={() => {
            handleScriptScroll();
            updateReadingMarker();
          }}
        >
          {timeline && timeline.length > 0 ? (
            <>
              {timeline.map((beat, bi) => {
                // 进度: 已播 = 黑; 正在播 = 句内黑/浅灰分界逐字右移 (黑色推进);
                // 未播 = 浅灰。全部是 currentTime 的纯函数 — seek/续听/重听自动正确。
                const beatPlayed = beat.end <= currentTime + 0.05;
                const beatIsActive = withinActiveBeat && bi === activeBeatIdx;
                const beatLevelActive = beatIsActive && beat.sentences.length === 0;
                return (
                  <p
                    key={bi}
                    className={`lesson-script-line lesson-script-beat${beatLevelActive ? " beat-current" : ""}${
                      !beatPlayed && !beatIsActive && beat.sentences.length === 0
                        ? " beat-upcoming"
                        : ""
                    }`}
                    data-start={beat.sentences.length === 0 ? beat.start : undefined}
                    data-end={beat.sentences.length === 0 ? beat.end : undefined}
                    data-text={beat.sentences.length === 0 ? beat.text : undefined}
                    ref={
                      beatLevelActive
                        ? (el) => {
                            activeElRef.current = el;
                          }
                        : undefined
                    }
                  >
                    {beat.sentences.length > 0
                      ? beat.sentences.map((sent, si) => {
                          const sentActive = beatIsActive && si === activeSentIdx;
                          const sentUpcoming = !sentActive && sent.end > currentTime + 0.001;
                          // 当前句初始分割点 (rAF 随后逐字推进); 非当前句为纯文本
                          const initK = sentActive
                            ? playedCharacterCount(sent.text, sent.start, sent.end, currentTime)
                            : 0;
                          return (
                            <span
                              key={si}
                              className={`script-sentence${sentActive ? " current" : ""}${
                                sentUpcoming ? " upcoming" : ""
                              }`}
                              data-start={sent.start}
                              data-end={sent.end}
                              data-text={sentActive ? sent.text : undefined}
                              ref={
                                sentActive
                                  ? (el) => {
                                      activeElRef.current = el;
                                    }
                                  : undefined
                              }
                            >
                              {sentActive ? (
                                <>
                                  <span className="sent-fill">{sent.text.slice(0, initK)}</span>
                                  <span className="sent-rest">{sent.text.slice(initK)}</span>
                                </>
                              ) : (
                                sent.text
                              )}
                            </span>
                          );
                        })
                      : beatLevelActive
                        ? (() => {
                            const initK = playedCharacterCount(
                              beat.text,
                              beat.start,
                              beat.end,
                              currentTime,
                            );
                            return (
                              <>
                                <span className="sent-fill">{beat.text.slice(0, initK)}</span>
                                <span className="sent-rest">{beat.text.slice(initK)}</span>
                              </>
                            );
                          })()
                        : beat.text}
                  </p>
                );
              })}
              {isPreparing && (
                <p className="lesson-script-generating">
                  <span className="generating-dots">正在生成</span>
                </p>
              )}
            </>
          ) : lesson.script_text ? (
            <>
              {lesson.script_text.split("\n").map((line, i) =>
                line.trim() ? (
                  <p key={i} className="lesson-script-line">
                    {line}
                  </p>
                ) : (
                  <br key={i} />
                ),
              )}
              {isPreparing && (
                <p className="lesson-script-generating">
                  <span className="generating-dots">正在生成</span>
                </p>
              )}
            </>
          ) : (
            isPreparing && (
              <div className="lesson-script-placeholder">
                <p className="lesson-script-generating">
                  <span className="generating-dots">正在生成文稿</span>
                </p>
              </div>
            )
          )}

          {/* Footer hint: 放在滚动容器内(文稿末尾, 滚到底才可见), 不常驻视口 */}
          <div className="lesson-player-footer">
            {lesson.status === "ready" ? (
              <>
                <p className="lesson-footer-hint">课堂已保存，可反复收听</p>
              </>
            ) : (
              <p className="lesson-footer-hint">课堂正在生成中，后续内容将自动追加</p>
            )}
          </div>
        </div>

        {/* 脱离跟随时的一键回位: 平滑滚回当前句并恢复跟随 */}
        {!chatOpen && (
          <div className="lesson-floating-actions">
            {backBtn && withinActiveBeat && (
              <button
                type="button"
                className={`lesson-back-to-live dir-${backBtn.dir}`}
                {...returnPress.props}
                onClick={(event) => {
                  if (!returnPress.shouldCancel(event)) handleBackToLive();
                }}
              >
                <svg
                  viewBox="0 0 24 24"
                  fill="currentColor"
                  width="16"
                  height="16"
                  aria-hidden="true"
                >
                  <path d="M12 15.5 4.5 8l1.4-1.4 6.1 6.1 6.1-6.1L19.5 8Z" />
                </svg>
                回到当前播放
              </button>
            )}
            <PressButton
              className="lesson-ask-button"
              aria-label="打开课程答疑"
              aria-haspopup="dialog"
              aria-expanded={chatOpen}
              disabled={!lesson.script_text?.trim()}
              onClick={() => {
                useLessonPlayerStore.getState().pause();
                setSpeedOpen(false);
                setChatOpen(true);
              }}
            >
              <svg
                viewBox="0 0 24 24"
                width="21"
                height="21"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.7"
                aria-hidden="true"
              >
                <path d="M20 11a7 7 0 0 1-7 7H7l-4 3V7a4 4 0 0 1 4-4h9a4 4 0 0 1 4 4Z" />
                <path d="M7 8h9M7 12h6" />
              </svg>
              问 AI
            </PressButton>
          </div>
        )}
      </div>
    </div>
  );
};

export default EasyLessonPlayer;
