import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import EasyLessonPanel from "@/components/EasyLessonPanel";
import PressButton from "@/components/ui/PressButton";
import { useCachedRefresh } from "@/hooks/useCachedRefresh";
import { useAuthStore } from "@/stores/auth";
import PageHeader from "@/components/PageHeader";
import StateView from "@/components/ui/StateView";
import UIIcon from "@/components/ui/UIIcon";
import AudioMotif from "@/components/lesson/AudioMotif";
import LessonVisualThumbnail from "@/components/lesson/LessonVisualThumbnail";
import "@/styles/lesson-visual.css";
import { getLibraryLessons, LESSON_COMPLETED_EVENT } from "@/services/easyLesson";
import type { LibraryLessonItem } from "@/services/easyLesson";
import { formatEstimatedDuration, formatPastDateTime } from "@/utils/timeFormat";

const LIMIT = 50;
const loadLibrary = () => getLibraryLessons(0, LIMIT);
function dayLabel(item: LibraryLessonItem): string {
  const date = new Date(item.audio_completed_at ?? item.created_at ?? item.lesson_date);
  const now = new Date();
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (date.toDateString() === now.toDateString()) return "今天";
  if (date.toDateString() === yesterday.toDateString()) return "昨天";
  return `${date.getFullYear() !== now.getFullYear() ? `${date.getFullYear()}年` : ""}${date.getMonth() + 1}月${date.getDate()}日`;
}

export default function ListenedLessons() {
  const [params, setParams] = useSearchParams();
  const reservations = params.get("tab") === "reservations";
  return (
    <div className={`page sound-library${reservations ? " sound-library--bookings" : ""}`}>
      <PageHeader title="我的课堂" />
      <div className="sound-library-tabs" role="tablist" aria-label="我的课堂分类">
        <PressButton
          role="tab"
          id="lesson-library-tab"
          aria-controls="lesson-library-panel"
          aria-selected={!reservations}
          onClick={() => setParams({}, { replace: true })}
        >
          全部课堂
        </PressButton>
        <PressButton
          role="tab"
          id="lesson-bookings-tab"
          aria-controls="lesson-library-panel"
          aria-selected={reservations}
          onClick={() => setParams({ tab: "reservations" }, { replace: true })}
        >
          预约安排
        </PressButton>
      </div>
      <div
        id="lesson-library-panel"
        className="sound-library-panel"
        role="tabpanel"
        aria-labelledby={reservations ? "lesson-bookings-tab" : "lesson-library-tab"}
      >
        {reservations ? <EasyLessonPanel arrangements /> : <LibraryLessons />}
      </div>
    </div>
  );
}

function LibraryLessons() {
  const navigate = useNavigate();
  const scope = useAuthStore((state) => state.user?.id ?? "anonymous");
  const {
    data,
    loading,
    error: refreshError,
    refresh,
  } = useCachedRefresh({
    namespace: "lesson-library-preview",
    version: 2,
    scope,
    fetcher: loadLibrary,
    sameLocalDay: true,
  });
  const [extra, setExtra] = useState<LibraryLessonItem[]>([]);
  useEffect(() => {
    const completed = (event: Event) => {
      const lessonId = (event as CustomEvent<{ lessonId: string }>).detail?.lessonId;
      setExtra((previous) =>
        previous.map((item) =>
          item.lesson_id === lessonId ? { ...item, listened_at: new Date().toISOString() } : item,
        ),
      );
      void refresh();
    };
    window.addEventListener(LESSON_COMPLETED_EVENT, completed);
    return () => window.removeEventListener(LESSON_COMPLETED_EVENT, completed);
  }, [refresh]);
  const [loadingMore, setLoadingMore] = useState(false);
  const [moreError, setMoreError] = useState(false);
  const lock = useRef(false);
  const sentinel = useRef<HTMLDivElement>(null);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const items = [
    ...new Map([...(data?.items ?? []), ...extra].map((item) => [item.id, item])).values(),
  ];
  const hasMore = items.length < (data?.total ?? 0);
  const error = refreshError || moreError;
  const load = useCallback(
    async (initial = false) => {
      if (initial) {
        setExtra([]);
        setMoreError(false);
        await refresh();
        return;
      }
      if (lock.current || !hasMore) return;
      lock.current = true;
      setLoadingMore(true);
      setMoreError(false);
      try {
        const next = await getLibraryLessons(items.length, LIMIT);
        if (mounted.current) setExtra((previous) => [...previous, ...next.items]);
      } catch {
        if (mounted.current) setMoreError(true);
      } finally {
        lock.current = false;
        if (mounted.current) setLoadingMore(false);
      }
    },
    [refresh, hasMore, items.length],
  );
  useEffect(() => {
    const node = sentinel.current;
    if (!node || !hasMore || error) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries[0]?.isIntersecting) void load();
      },
      { rootMargin: "200px" },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [hasMore, error, load]);
  const groups = new Map<string, LibraryLessonItem[]>();
  for (const item of items) {
    const label = dayLabel(item);
    groups.set(label, [...(groups.get(label) ?? []), item]);
  }
  return (
    <div className="sound-library-lessons">
      {loading ? (
        <StateView title="正在加载课堂" />
      ) : error && !items.length ? (
        <StateView
          error
          title="课堂加载失败"
          message="请检查网络后重试"
          action={
            <PressButton type="button" className="sound-secondary" onClick={() => void load(true)}>
              重新加载
            </PressButton>
          }
        />
      ) : !items.length ? (
        <StateView
          title="还没有音频课堂"
          message="从正在学的知识点，准备第一堂课"
          action={
            <PressButton
              type="button"
              className="sound-primary"
              onClick={() => navigate("/scenes/lessons")}
            >
              创建课堂
            </PressButton>
          }
        />
      ) : (
        <>
          {[...groups].map(([label, lessons]) => (
            <section className="sound-library-group" key={label}>
              <h3 className="sound-section-label">{label}</h3>
              {lessons.map((item) => (
                <LibraryLessonRow
                  key={item.id}
                  item={item}
                  onPlay={(id) => navigate(`/scenes/lesson/${id}`)}
                />
              ))}
            </section>
          ))}
          {error && (
            <div className="sound-notice" role="status">
              更多课堂加载失败
              <PressButton type="button" className="ui-text-button" onClick={() => void load()}>
                重试
              </PressButton>
            </div>
          )}
          <div ref={sentinel} className="sound-meta sound-library-end">
            {loadingMore ? "正在加载…" : !hasMore && items.length >= LIMIT ? "没有更多课堂了" : ""}
          </div>
        </>
      )}
    </div>
  );
}

function LibraryLessonRow({
  item,
  onPlay,
}: {
  item: LibraryLessonItem;
  onPlay: (id: string) => void;
}) {
  const failed = item.status === "failed";
  const illustrated = item.presentation_mode === "illustrated" && !failed;
  const title = item.kp_titles?.length ? item.kp_titles.join("、") : item.kp_title || "音频课堂";
  const className = `sound-library-item sound-library-item--${failed ? "failed" : item.listened_at ? "listened" : "unheard"}${illustrated ? " lesson-visual-library-card" : ""}`;
  const label = `${title}，${failed ? "生成失败" : item.listened_at ? "已听完" : "未听完"}`;
  const content = (
    <>
      {failed ? (
        <span className="sound-library-failure-icon" aria-hidden="true">
          <UIIcon name="warning" width="24" height="24" />
        </span>
      ) : illustrated && item.lesson_id ? (
        <LessonVisualThumbnail lessonId={item.lesson_id} />
      ) : (
        <AudioMotif variant="wave" compact />
      )}
      <span>
        {illustrated && <span className="sound-tag">画着讲</span>}
        <strong>{title}</strong>
        {failed ? (
          <small>
            <span className="sound-library-failure-label">生成失败</span>
          </small>
        ) : (
          <small>
            {item.duration_seconds ? formatEstimatedDuration(item.duration_seconds) : "音频课堂"}
          </small>
        )}
        <small>
          {formatPastDateTime(item.audio_completed_at ?? item.created_at ?? item.lesson_date)}
        </small>
      </span>
      {!failed &&
        (illustrated ? (
          <span className="lesson-visual-card-play" aria-hidden="true">
            <UIIcon name="play" width="20" height="20" />
          </span>
        ) : (
          <UIIcon name={item.listened_at ? "check" : "play"} width="18" height="18" />
        ))}
    </>
  );
  if (failed)
    return (
      <div className={className} role="article" aria-label={label}>
        {content}
      </div>
    );
  return (
    <PressButton
      type="button"
      className={className}
      aria-label={label}
      onClick={() => {
        if (item.lesson_id) onPlay(item.lesson_id);
      }}
    >
      {content}
    </PressButton>
  );
}
