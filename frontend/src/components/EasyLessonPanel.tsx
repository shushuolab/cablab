import { cancelLessonVisual } from "@/services/lessonVisual";
import { useState, useEffect, useCallback, useRef } from "react";
import { useNavigate } from "react-router-dom";
import { getLessonDetail, getLibraryLessons, LESSON_COMPLETED_EVENT } from "@/services/easyLesson";
import type { ReservationSummary, LibraryLessonItem, ReadyLesson } from "@/services/easyLesson";
import {
  cancelReservation,
  listReservations,
  formatReservationTime,
} from "@/services/lessonReservation";
import type { Reservation } from "@/services/lessonReservation";
import {
  cancelReservationNotification,
  syncReservationNotifications,
} from "@/services/notifications";
import { useToastStore } from "@/stores/toast";
import { useLessonPlayerStore } from "@/stores/lessonPlayer";
import { useAuthStore } from "@/stores/auth";
import { useCachedRefresh } from "@/hooks/useCachedRefresh";
import { useLessonStatus } from "@/hooks/useLessonStatus";
import { useLessonTargets } from "@/hooks/useLessonTargets";
import { usePressFeedback } from "@/hooks/usePressFeedback";
import { useLessonPlayerCapsule } from "@/hooks/useLessonPlayerCapsule";
import { AppError } from "@/services/api";
import { completeGuide } from "@/stores/onboarding";
import { clearStaleAudio } from "@/utils/audioCache";
import { lessonArrangementSummary } from "@/utils/lessonArrangements";
import { formatEstimatedDuration } from "@/utils/timeFormat";
import type { KnowledgePoint, Outline } from "@/types/outline";
import LessonKpPicker from "./LessonKpPicker";
import LessonReservationSheet from "./LessonReservationSheet";
import LessonReminderPermission from "./LessonReminderPermission";
import PressButton from "./ui/PressButton";
import LessonTargetPicker from "./lesson/LessonTargetPicker";
import AudioMotif from "./lesson/AudioMotif";
import LessonPreparingMascot from "./lesson/LessonPreparingMascot";
import LessonStopButton from "./lesson/LessonStopButton";
import LessonAudioEntry from "./lesson/LessonAudioEntry";
import AlertDialog from "./AlertDialog";
import PageHeader from "./PageHeader";
import StateView from "./ui/StateView";
import BottomSheet from "./ui/BottomSheet";
import UIIcon from "./ui/UIIcon";
const FAST_POLL_INTERVAL = 2000; // 准备中 2s 轮询
const SLOW_POLL_INTERVAL = 15000; // 预约进行中 15s 轮询
function todayStr(): string {
  const d = new Date();
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

const loadLessonLibrary = () => getLibraryLessons(0, 50);

const reservationLabels: Record<ReservationSummary["status"], string> = {
  pending: "待备课",
  generating: "备课中",
  ready: "已备好",
  failed: "准备失败",
  cancelled: "已取消",
};
const titleOf = (item: { kp_titles?: string[]; kp_title?: string }) =>
  item.kp_titles?.length ? item.kp_titles.join("、") : item.kp_title || "音频课堂";

export default function EasyLessonPanel({ arrangements = false }: { arrangements?: boolean }) {
  const scope = useAuthStore((state) => state.user?.id ?? "anonymous");
  return <EasyLessonPanelContent key={scope} scope={scope} arrangements={arrangements} />;
}

function EasyLessonPanelContent({ scope, arrangements }: { scope: string; arrangements: boolean }) {
  const reservationPress = usePressFeedback();
  const instantPress = usePressFeedback();
  const targetPress = usePressFeedback();
  const preparingPress = usePressFeedback();
  const summaryPress = usePressFeedback();
  const preparationSummaryPress = usePressFeedback();
  const [preparationDetails, setPreparationDetails] = useState(false);
  const playerVisible = useLessonPlayerCapsule();
  const actionsRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const actions = actionsRef.current;
    const layout = actions?.closest<HTMLElement>(".app-layout");
    if (!actions || !layout) return;
    const update = () =>
      layout.style.setProperty("--lesson-actions-height", `${actions.offsetHeight}px`);
    update();
    const observer = new ResizeObserver(update);
    observer.observe(actions);
    return () => {
      observer.disconnect();
      layout.style.removeProperty("--lesson-actions-height");
    };
  }, []);
  const navigate = useNavigate();
  const target = useLessonTargets();
  const showToast = useToastStore((state) => state.showToast);
  const {
    data: status,
    loading: statusLoading,
    error: statusError,
    refresh: refreshStatus,
  } = useLessonStatus();
  const {
    data: bookings,
    loading: bookingsLoading,
    error: bookingsError,
    refresh: refreshBookings,
  } = useCachedRefresh({
    namespace: "lesson-bookings",
    version: 1,
    scope,
    fetcher: listReservations,
    sameLocalDay: true,
  });
  const [pickerMode, setPickerMode] = useState<"realtime" | "reserve" | null>(null);
  const [bookingOpen, setBookingOpen] = useState(false);
  const [repeatBooking, setRepeatBooking] = useState<Reservation | null>(null);
  const [reserveSelection, setReserveSelection] = useState<{
    kps: KnowledgePoint[];
    outlineId: string;
  } | null>(null);
  const [choosingTarget, setChoosingTarget] = useState(false);
  const [reservationPickerOutline, setReservationPickerOutline] = useState<Outline | null>(null);
  const [instantSelection, setInstantSelection] = useState<{
    kps: KnowledgePoint[];
    outline: Outline;
  } | null>(null);
  const [reservationMenu, setReservationMenu] = useState<ReservationSummary | null>(null);
  const [cancelTarget, setCancelTarget] = useState<ReservationSummary | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const cancelLock = useRef(false);
  const [preparingTitle, setPreparingTitle] = useState("");
  const { data: cachedLibrary, refresh: refreshLibrary } = useCachedRefresh({
    namespace: "lesson-library-preview",
    version: 2,
    scope,
    fetcher: loadLessonLibrary,
    sameLocalDay: true,
  });
  useEffect(() => {
    const completed = () => void refreshLibrary();
    window.addEventListener(LESSON_COMPLETED_EVENT, completed);
    return () => window.removeEventListener(LESSON_COMPLETED_EVENT, completed);
  }, [refreshLibrary]);
  const library: LibraryLessonItem[] = cachedLibrary?.items ?? [];
  const playerId = useLessonPlayerStore((state) => state.lessonId);
  const playerTime = useLessonPlayerStore((state) => state.currentTime);
  const playerEnded = useLessonPlayerStore((state) => state.playbackEnded);

  useEffect(() => {
    if (status) void syncReservationNotifications();
  }, [status]);
  useEffect(() => {
    void clearStaleAudio(todayStr()).catch(() => {});
  }, []);
  const preparing = status?.status === "preparing";
  const activeReservations = status?.reservations.some(
    (item) => item.status === "pending" || item.status === "generating",
  );
  useEffect(() => {
    if (!preparing && !activeReservations) return;
    const timer = setInterval(
      () => {
        void refreshStatus();
        if (arrangements) void refreshBookings();
      },
      preparing ? FAST_POLL_INTERVAL : SLOW_POLL_INTERVAL,
    );
    return () => clearInterval(timer);
  }, [preparing, activeReservations, refreshStatus, arrangements, refreshBookings]);
  const preparingId = status?.preparing_lesson_id;
  const loadPreparingTitle = useCallback(
    async () => ({
      lessonId: preparingId,
      title: preparingId ? titleOf(await getLessonDetail(preparingId)) : "",
    }),
    [preparingId],
  );
  const { data: preparingDetail } = useCachedRefresh({
    namespace: "lesson-preparing-title",
    version: 1,
    scope: `${scope}:${preparingId ?? "none"}`,
    fetcher: loadPreparingTitle,
    sameLocalDay: true,
  });
  const displayedPreparingTitle =
    preparingDetail?.lessonId === preparingId
      ? preparingDetail?.title || preparingTitle
      : preparingTitle;
  // The status may include the same completed appointment in both collections.
  const readyMap = new Map<string, ReadyLesson>();
  for (const lesson of status?.today_ready_lessons ?? []) readyMap.set(lesson.lesson_id, lesson);
  for (const item of status?.reservations ?? []) {
    if (item.status === "ready" && item.lesson_id && !readyMap.has(item.lesson_id)) {
      readyMap.set(item.lesson_id, {
        lesson_id: item.lesson_id,
        kp_id: item.kp_id,
        kp_ids: item.kp_ids,
        kp_title: item.kp_title,
        kp_titles: item.kp_titles,
        listened: false,
      });
    }
  }
  const readyLessons = [...readyMap.values()].filter(
    (lesson) =>
      !lesson.listened &&
      !library.some((item) => item.lesson_id === lesson.lesson_id && item.listened_at),
  );
  const readyKey = readyLessons.map((item) => item.lesson_id).join(",");
  const previousReadyKey = useRef(readyKey);
  useEffect(() => {
    if (readyKey && previousReadyKey.current !== readyKey) void refreshLibrary();
    previousReadyKey.current = readyKey;
  }, [readyKey, refreshLibrary]);
  const reservations = (arrangements ? (bookings ?? []) : (status?.reservations ?? []))
    .filter(
      (item) =>
        item.status !== "cancelled" &&
        item.status !== "ready" &&
        (arrangements || item.status !== "failed"),
    )
    .sort((a, b) => Date.parse(a.scheduled_at) - Date.parse(b.scheduled_at));
  const generating = reservations.filter((item) => item.status === "generating");
  const showRealtimePreparation =
    preparing &&
    !readyMap.has(preparingId ?? "") &&
    !generating.some((item) => item.lesson_id && item.lesson_id === preparingId);
  const reservationPreparation =
    !arrangements && !readyLessons.length && !showRealtimePreparation ? generating[0] : undefined;
  const multiple = readyLessons.length > 1;
  const compactReservations = arrangements || multiple;
  const arrangementSummary = lessonArrangementSummary(status?.reservations ?? []);
  // 选择内容期间固定底层预约页的目标，避免重建 portal 后盖住仍打开的选择器。
  const bookingOutline = pickerMode === "reserve" ? reservationPickerOutline : target.outline;
  const selectedKps =
    reserveSelection && reserveSelection.outlineId === bookingOutline?.id
      ? reserveSelection.kps
      : repeatBooking && bookingOutline && repeatBooking.outline_id === bookingOutline.id
        ? bookingOutline.knowledge_points.filter((kp) =>
            (repeatBooking.kp_ids?.length ? repeatBooking.kp_ids : [repeatBooking.kp_id]).includes(
              kp.id,
            ),
          )
        : [];
  const hasContent = readyLessons.length > 0 || showRealtimePreparation || generating.length > 0;
  const singleReady = !arrangements && readyLessons.length === 1;
  const canListenWhilePreparing = (status?.preparing_sections_finalized ?? 0) > 0 && !!preparingId;
  const openNew = () => {
    completeGuide("lessons");
    setPickerMode("realtime");
  };
  const play = (id: string) => {
    setPickerMode(null);
    setBookingOpen(false);
    navigate(`/scenes/lesson/${id}`);
  };
  const cancel = async () => {
    if (!cancelTarget || cancelLock.current) return;
    cancelLock.current = true;
    setCancelling(true);
    try {
      await cancelReservation(cancelTarget.id);
      void cancelReservationNotification(cancelTarget.id);
      await Promise.all([refreshStatus(), refreshBookings()]);
      setCancelTarget(null);
      showToast("已取消预约");
    } catch (error) {
      showToast(error instanceof AppError ? error.detail : "取消失败，请重试");
    } finally {
      setCancelling(false);
      cancelLock.current = false;
    }
  };
  const initialLoading =
    statusLoading || (arrangements && bookingsLoading) || (!status && !statusError);
  const afterStop = () => {
    setPreparationDetails(false);
    setReservationMenu(null);
    void Promise.all([refreshStatus(), refreshBookings(), refreshLibrary()]);
  };
  const renderPreparation = (statusOnly = false) => (
    <section
      className={`sound-preparing${multiple ? " sound-preparing--compact" : ""}`}
      aria-label="正在准备的课堂"
    >
      <p className="sound-description">即时课堂 · 准备中</p>
      <h3 className="sound-course-title">{displayedPreparingTitle || "正在准备你的课堂"}</h3>
      <LessonPreparingMascot compact={multiple} />
      <div className="sound-heading-row">
        <strong>
          {status?.preparing_stage === "stopping"
            ? "正在停止备课"
            : (status?.preparing_sections_finalized ?? 0) > 0
              ? "首节已备好"
              : "正在整理讲解内容"}
        </strong>
        <span className="sound-tag">
          {status?.preparing_sections_finalized ?? 0}
          {status?.preparing_total_sections
            ? ` / ${status.preparing_total_sections} 节`
            : " 节已就绪"}
        </span>
      </div>
      {!statusOnly && canListenWhilePreparing && preparingId && (
        <button
          type="button"
          className="sound-primary sound-preparing-play"
          disabled={status?.preparing_stage === "stopping"}
          {...preparingPress.props}
          onClick={(event) => {
            if (!preparingPress.shouldCancel(event)) play(preparingId);
          }}
        >
          <UIIcon name="play" width="17" height="17" />
          开始收听
        </button>
      )}
      <div
        className="sound-progress"
        role="progressbar"
        aria-label="课堂准备进度"
        aria-valuenow={Math.max(0, Math.min(100, status?.preparing_progress ?? 0))}
        aria-valuemin={0}
        aria-valuemax={100}
      >
        <span
          style={{
            width: `${Math.max(0, Math.min(100, status?.preparing_progress ?? 0))}%`,
          }}
        />
      </div>
      <p className="sound-description">
        {status?.preparing_message || "课堂会继续准备，可以先离开此页面。"}
      </p>
      {!statusOnly && preparingId && (
        <LessonStopButton lessonId={preparingId} onStopped={afterStop} />
      )}
    </section>
  );
  const renderReservationPreparation = (item: ReservationSummary) => (
    <section className="sound-preparing sound-preparing--reservation" aria-label="正在准备的课堂">
      <h3 className="sound-course-title">{titleOf(item)}</h3>
      <LessonPreparingMascot />
      <strong className="sound-preparing-status">
        {item.presentation_mode === "illustrated" && item.audio_ready
          ? "正在制作图解"
          : "正在细致备课"}
      </strong>
      <p className="sound-description">完成后会自动更新，可以先离开此页面</p>
      <PressButton
        className="ui-text-button sound-preparing-details"
        onClick={() => setPreparationDetails(true)}
      >
        {generating.length > 1 ? `${generating.length} 堂课堂备课中 · 查看详情` : "备课详情"}
        <UIIcon name="next" width="14" height="14" />
      </PressButton>
    </section>
  );
  const renderReservationGroup = (
    title: string,
    items: ReservationSummary[],
    compact = compactReservations,
    statusOnly = false,
  ) =>
    items.length > 0 && (
      <section className="sound-reservation-group" aria-label={title}>
        {compact && (
          <h3 className="sound-section-label">
            {title}
            <span>{items.length}</span>
          </h3>
        )}
        {items.map((item) => (
          <div
            className={`sound-reservation sound-reservation--${item.status}${!compact ? " sound-reservation--spotlight" : ""}`}
            key={item.id}
          >
            {item.status === "generating" ? (
              <LessonPreparingMascot compact />
            ) : !compact ? (
              <AudioMotif compact />
            ) : (
              <span className="sound-reservation-icon" aria-hidden="true">
                <UIIcon name={item.status === "failed" ? "warning" : "clock"} />
              </span>
            )}
            <div className="sound-reservation-copy">
              {!compact && (
                <p className="sound-reservation-time">{formatReservationTime(item.scheduled_at)}</p>
              )}
              <h3>{titleOf(item)}</h3>
              <p className="sound-meta">
                {compact && `${formatReservationTime(item.scheduled_at)} · `}
                {item.duration_minutes} 分钟
                {item.presentation_mode === "illustrated" ? " · 画着讲" : ""}
              </p>
              {!compact && (
                <p className="sound-reservation-state">
                  {item.visual_progress || reservationLabels[item.status]}
                </p>
              )}
              {item.status === "failed" && (
                <p className="sound-error" role="status">
                  {item.fail_reason || "这次课堂未能准备完成，请稍后重新预约。"}
                </p>
              )}
            </div>
            <div className="sound-reservation-controls">
              {!statusOnly &&
                item.status === "generating" &&
                item.lesson_id &&
                !item.audio_ready && (
                  <LessonStopButton
                    lessonId={item.lesson_id}
                    reservationId={item.id}
                    onStopped={afterStop}
                  />
                )}
              {!statusOnly &&
                item.status === "generating" &&
                item.audio_ready &&
                item.lesson_id &&
                item.presentation_mode === "illustrated" && (
                  <PressButton
                    className="ui-text-button"
                    onClick={() => {
                      void cancelLessonVisual(item.lesson_id!)
                        .then(() => {
                          showToast("已停止图解制作，语音和原文已保留");
                          afterStop();
                        })
                        .catch(() => showToast("停止失败，请重试"));
                    }}
                  >
                    停止图解
                  </PressButton>
                )}
              {compact && (
                <span className="sound-meta">
                  {item.visual_progress || reservationLabels[item.status]}
                </span>
              )}
              {!statusOnly && (
                <PressButton
                  type="button"
                  className={!compact ? "ui-text-button" : "ui-icon-button"}
                  aria-label={`查看预约：${titleOf(item)}`}
                  onClick={() => setReservationMenu(item)}
                >
                  {!compact ? "管理预约" : <UIIcon name="more" width="18" height="18" />}
                </PressButton>
              )}
            </div>
          </div>
        ))}
      </section>
    );
  return (
    <div
      className={`lesson-panel sound-classroom sound-overview${arrangements ? " sound-bookings-panel" : ""}${!arrangements && !readyLessons.length && (generating.length || showRealtimePreparation) ? " sound-overview--waiting" : ""}${multiple ? " sound-overview--multiple" : ""}${singleReady && (showRealtimePreparation || generating.length) ? " sound-overview--mixed" : ""}`}
    >
      {!arrangements && (
        <PageHeader
          title="轻松一课"
          extra={
            <PressButton
              type="button"
              className="ui-text-button"
              onClick={() => navigate("/scenes/lessons/library")}
            >
              我的课堂
            </PressButton>
          }
        />
      )}
      <div
        className={`sound-classroom-scroll${singleReady ? " sound-classroom-scroll--single-ready" : ""}${reservationPreparation ? " sound-classroom-scroll--preparing" : ""}`}
        tabIndex={0}
        aria-label="课堂与收听安排"
      >
        {!arrangements && !reservationPreparation && target.outline && (
          <div className="sound-target-context">
            <button
              type="button"
              className="sound-target sound-target-chip"
              {...targetPress.props}
              aria-label={`新课堂的学习目标：${target.outline.domain}`}
              onClick={(event) => {
                if (!targetPress.shouldCancel(event)) setChoosingTarget(true);
              }}
            >
              <UIIcon name="target" width="16" height="16" />
              <strong>{target.outline.domain}</strong>
              <UIIcon name="next" width="14" height="14" />
            </button>
            {multiple && (
              <p className="sound-overview-count">
                {readyLessons.length} 堂可听 · {generating.length + Number(showRealtimePreparation)}{" "}
                堂备课中
              </p>
            )}
          </div>
        )}
        {!arrangements && !reservationPreparation && arrangementSummary && (
          <button
            type="button"
            className="sound-arrangement-summary"
            {...summaryPress.props}
            onClick={(event) => {
              if (!summaryPress.shouldCancel(event))
                navigate("/scenes/lessons/library?tab=reservations");
            }}
          >
            <UIIcon name="calendar" width="20" height="20" />
            <span>
              <strong>{arrangementSummary.title}</strong>
              <small>{arrangementSummary.detail}</small>
            </span>
            <UIIcon name="next" width="16" height="16" />
          </button>
        )}
        {initialLoading ? (
          <StateView title="正在加载课堂" />
        ) : !status && statusError ? (
          <StateView
            error
            title="课堂加载失败"
            message="请检查网络后重试"
            action={
              <PressButton
                type="button"
                className="sound-secondary"
                onClick={() => void refreshStatus()}
              >
                重新加载
              </PressButton>
            }
          />
        ) : (
          <>
            {statusError && (
              <div className="sound-notice" role="status">
                课堂状态更新失败
                <PressButton
                  type="button"
                  className="ui-text-button"
                  onClick={() => void refreshStatus()}
                >
                  重试
                </PressButton>
              </div>
            )}
            {target.error && (
              <div className="sound-notice" role="status">
                学习内容加载失败
                <PressButton type="button" className="ui-text-button" onClick={target.retry}>
                  重新加载
                </PressButton>
              </div>
            )}
            {!arrangements &&
              !hasContent &&
              (target.loading && !target.outline ? (
                <StateView title="正在加载学习内容" />
              ) : (
                !target.error && (
                  <div className="sound-empty sound-welcome">
                    <AudioMotif />
                    <h3>
                      {target.outline
                        ? target.outline.knowledge_points.length
                          ? "提前备课，细致讲解"
                          : "知识点准备中"
                        : "先创建学习目标"}
                    </h3>
                    <p>
                      {target.outline
                        ? target.outline.knowledge_points.length
                          ? "预约下一次收听，内容提前备好。"
                          : "知识点准备完成后，即可预约音频课堂。"
                        : "创建目标后，就能将知识点变成音频课堂。"}
                    </p>
                    {target.outline && !target.outline.knowledge_points.length && (
                      <PressButton type="button" className="ui-text-button" onClick={target.retry}>
                        刷新知识点
                      </PressButton>
                    )}
                  </div>
                )
              ))}
            {reservationPreparation && renderReservationPreparation(reservationPreparation)}
            {!arrangements && readyLessons.length > 0 && (
              <section
                className={multiple ? "sound-ready-group" : "sound-course-card sound-single-course"}
                aria-label="可收听的课堂"
              >
                {multiple && (
                  <h3 className="sound-section-label">
                    可收听<span>{readyLessons.length}</span>
                  </h3>
                )}
                {readyLessons.map((lesson) => {
                  const meta = library.find((item) => item.lesson_id === lesson.lesson_id);
                  const resume = lesson.lesson_id === playerId && !playerEnded;
                  return (
                    <LessonAudioEntry
                      key={lesson.lesson_id}
                      lessonId={lesson.lesson_id}
                      title={titleOf(lesson)}
                      compact={multiple}
                      illustrated={meta?.presentation_mode === "illustrated"}
                      active={resume}
                      duration={
                        meta?.duration_seconds
                          ? formatEstimatedDuration(meta.duration_seconds)
                          : undefined
                      }
                      state={
                        meta?.presentation_mode === "illustrated" && meta.visual_status !== "ready"
                          ? ["failed", "cancelled"].includes(meta.visual_status ?? "")
                            ? "图解未完成"
                            : "图解准备中"
                          : resume
                            ? `已听至 ${Math.floor(playerTime / 60)}:${String(Math.floor(playerTime % 60)).padStart(2, "0")}`
                            : lesson.listened || meta?.listened_at
                              ? "已听完"
                              : meta?.playback_started_at
                                ? "未听完"
                                : "未收听"
                      }
                      action={
                        resume
                          ? "继续收听"
                          : lesson.listened || meta?.listened_at
                            ? "重新收听"
                            : "播放课堂"
                      }
                      onPlay={() => play(lesson.lesson_id)}
                    />
                  );
                })}
              </section>
            )}
            {!arrangements &&
              showRealtimePreparation &&
              !readyLessons.length &&
              renderPreparation()}
            {!arrangements &&
              readyLessons.length > 0 &&
              (showRealtimePreparation || generating.length > 0) && (
                <button
                  type="button"
                  className="sound-preparation-summary"
                  {...preparationSummaryPress.props}
                  onClick={(event) => {
                    if (preparationSummaryPress.shouldCancel(event)) return;
                    setPreparationDetails(true);
                  }}
                >
                  <LessonPreparingMascot compact />
                  <span>{generating.length + Number(showRealtimePreparation)} 堂课堂备课中</span>
                  <strong>
                    {showRealtimePreparation
                      ? `${Math.round(Math.max(0, Math.min(100, status?.preparing_progress ?? 0)))}%`
                      : "查看"}
                  </strong>
                  <UIIcon name="next" width="16" height="16" />
                </button>
              )}
            {arrangements && (
              <>
                {renderReservationGroup("预约课堂", reservations)}
                {bookingsError && (
                  <div className="sound-notice" role="status">
                    预约加载失败
                    <PressButton
                      type="button"
                      className="ui-text-button"
                      onClick={() => void refreshBookings()}
                    >
                      重试
                    </PressButton>
                  </div>
                )}
                {!reservations.length && !bookingsLoading && !bookingsError && (
                  <StateView title="还没有预约" message="预约下一次收听，课堂会提前准备" />
                )}
              </>
            )}
            {arrangements && reservations.some((item) => item.status !== "failed") && (
              <LessonReminderPermission />
            )}
          </>
        )}
      </div>
      {preparationDetails && (
        <BottomSheet
          title="备课详情"
          className="sound-sheet sound-preparation-details"
          onClose={() => setPreparationDetails(false)}
        >
          {showRealtimePreparation && renderPreparation(true)}
          {renderReservationGroup("预约备课", generating, true, true)}
          {!showRealtimePreparation && !generating.length && (
            <StateView
              title="备课已结束"
              action={
                <PressButton className="sound-primary" onClick={() => setPreparationDetails(false)}>
                  返回课堂
                </PressButton>
              }
            />
          )}
        </BottomSheet>
      )}
      {playerVisible && <div className="sound-player-space" aria-hidden="true" />}
      <div className="sound-classroom-actions" ref={actionsRef}>
        <button
          type="button"
          className="sound-primary"
          {...reservationPress.props}
          disabled={
            target.loading ||
            !!target.error ||
            (!target.outline && target.targets.length > 0) ||
            (!!target.outline && !target.outline.knowledge_points.length)
          }
          onClick={(event) => {
            if (reservationPress.shouldCancel(event)) return;
            completeGuide("lessons");
            if (!target.outline) navigate("/outlines/new");
            else {
              setRepeatBooking(null);
              setBookingOpen(true);
            }
          }}
        >
          {!target.loading && !target.error && !target.outline && target.targets.length === 0
            ? "创建学习目标"
            : arrangements
              ? "新增预约"
              : "预约收听"}
        </button>
        {!arrangements && (
          <button
            type="button"
            className="ui-text-button sound-instant-action"
            {...instantPress.props}
            disabled={
              target.loading ||
              !!target.error ||
              !target.outline ||
              preparing ||
              !target.outline.knowledge_points.length
            }
            onClick={(event) => {
              if (!instantPress.shouldCancel(event)) openNew();
            }}
          >
            {preparing ? "即时课堂准备中" : "即时生成"}
          </button>
        )}
      </div>
      {reservationMenu && (
        <BottomSheet
          title="预约详情"
          className="sound-sheet sound-reservation-details"
          onClose={() => setReservationMenu(null)}
        >
          <span className="sound-tag">{reservationLabels[reservationMenu.status]}</span>
          <h3 className="sound-title">{titleOf(reservationMenu)}</h3>
          <p className="sound-description">
            {formatReservationTime(reservationMenu.scheduled_at)} ·{" "}
            {reservationMenu.duration_minutes} 分钟
          </p>
          {reservationMenu.requirements && (
            <p className="sound-description">{reservationMenu.requirements}</p>
          )}
          {reservationMenu.status === "failed" && (
            <p className="sound-error">
              {reservationMenu.fail_reason || "这次课堂未能准备完成，请稍后重新预约。"}
            </p>
          )}
          {reservationMenu.status === "failed" &&
            bookings?.find((item) => item.id === reservationMenu.id) && (
              <PressButton
                className="sound-secondary"
                onClick={() => {
                  if (
                    reservationMenu.presentation_mode === "illustrated" &&
                    reservationMenu.lesson_id
                  ) {
                    navigate(`/scenes/lesson/${reservationMenu.lesson_id}`);
                    setReservationMenu(null);
                    return;
                  }
                  const booking = bookings.find((item) => item.id === reservationMenu.id);
                  if (!booking) return;
                  setRepeatBooking(booking);
                  setReserveSelection(null);
                  target.select(booking.outline_id);
                  setReservationMenu(null);
                  setBookingOpen(true);
                }}
              >
                {reservationMenu.presentation_mode === "illustrated" && reservationMenu.lesson_id
                  ? "查看课堂"
                  : "重新预约"}
              </PressButton>
            )}
          {reservationMenu.status === "pending" && (
            <PressButton
              type="button"
              className="sound-secondary"
              onClick={() => {
                setCancelTarget(reservationMenu);
                setReservationMenu(null);
              }}
            >
              取消预约
            </PressButton>
          )}
        </BottomSheet>
      )}
      {bookingOpen &&
        (bookingOutline ? (
          <LessonReservationSheet
            key={bookingOutline.id}
            contentPending={target.loading}
            contentError={target.error}
            onRetryContent={target.retry}
            source={{
              kind: "kps",
              kps: selectedKps,
              outline: bookingOutline,
              reservation: repeatBooking ?? undefined,
            }}
            onChangeKp={() => {
              setReservationPickerOutline(bookingOutline);
              setPickerMode("reserve");
            }}
            onSaved={() => {
              void refreshStatus();
              void refreshBookings();
            }}
            onCreated={() => {
              setBookingOpen(false);
              setRepeatBooking(null);
              void refreshStatus();
              void refreshBookings();
            }}
            onClose={() => {
              setBookingOpen(false);
              setRepeatBooking(null);
            }}
          />
        ) : (
          <BottomSheet
            title="预约收听"
            presentation="page"
            className="sound-sheet"
            onClose={() => {
              setBookingOpen(false);
              setRepeatBooking(null);
            }}
          >
            <StateView
              title={target.error ? "学习内容加载失败" : "正在加载学习内容"}
              error={target.error}
              action={
                target.error ? (
                  <PressButton type="button" className="sound-secondary" onClick={target.retry}>
                    重试
                  </PressButton>
                ) : undefined
              }
            />
          </BottomSheet>
        ))}
      {instantSelection && (
        <LessonReservationSheet
          realtime
          source={{ kind: "kps", ...instantSelection }}
          onChangeKp={() => setPickerMode("realtime")}
          onCreated={() => setInstantSelection(null)}
          onPrepared={(result) => {
            setPreparingTitle(instantSelection.kps.map((kp) => kp.title).join("、"));
            setInstantSelection(null);
            if (result.status === "ready") play(result.lesson_id);
            else void refreshStatus();
          }}
          onClose={() => setInstantSelection(null)}
        />
      )}
      {pickerMode && (
        <LessonKpPicker
          target={target}
          readyLessons={[...readyMap.values()]}
          preparingKpIds={status?.preparing_kp_ids ?? []}
          mode={pickerMode}
          initialSelected={
            pickerMode === "reserve"
              ? selectedKps.map((kp) => kp.id)
              : (instantSelection?.kps.map((kp) => kp.id) ?? [])
          }
          onSelect={(kps, outline) => {
            if (pickerMode === "reserve") {
              setReserveSelection({ kps, outlineId: outline.id });
              setPickerMode(null);
            } else {
              setInstantSelection({ kps, outline });
              setPickerMode(null);
            }
          }}
          onClose={() => {
            setPickerMode(null);
          }}
        />
      )}
      {choosingTarget && (
        <LessonTargetPicker
          targets={target.targets}
          selectedId={target.selectedId}
          onClose={() => setChoosingTarget(false)}
          onSelect={(id) => {
            target.select(id);
            setChoosingTarget(false);
          }}
        />
      )}

      <AlertDialog
        open={!!cancelTarget}
        title="取消预约？"
        description={
          cancelTarget ? `「${titleOf(cancelTarget)}」将不再准备，已生成的课堂会保留。` : undefined
        }
        confirmText="取消预约"
        cancelText="保留预约"
        pending={cancelling}
        onConfirm={() => void cancel()}
        onCancel={() => setCancelTarget(null)}
      />
    </div>
  );
}
