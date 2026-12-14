import { Capacitor } from "@capacitor/core";
import { useCallback, useEffect, useRef, useState, type CSSProperties } from "react";
import { AppError } from "@/services/api";
import type { LessonDetail } from "@/services/easyLesson";
import {
  getLessonVisual,
  getVisualAsset,
  retryLessonVisual,
  setLessonFullscreen,
} from "@/services/lessonVisual";
import type { LessonVisualResponse } from "@/services/lessonVisual";
import { getPlayerTime, useLessonPlayerStore } from "@/stores/lessonPlayer";
import { onBackPress } from "@/utils/backIntercept";
import { getCachedVisual, storeVisual } from "@/utils/audioCache";
import { useToastStore } from "@/stores/toast";
import PressButton from "@/components/ui/PressButton";
import UIIcon from "@/components/ui/UIIcon";
import LessonSpeedPopover from "@/components/LessonSpeedPopover";
import LessonChatSheet from "./LessonChatSheet";
import LessonVisualBoard from "./LessonVisualBoard";
import LessonCaptions from "./LessonCaptions";
import AIGeneratedNotice from "@/components/common/AIGeneratedNotice";
import "@/styles/lesson-visual.css";

const time = (value: number) =>
  `${Math.floor(Math.max(0, value) / 60)}:${Math.floor(Math.max(0, value) % 60)
    .toString()
    .padStart(2, "0")}`;

function SkipIcon({ forward = false }: { forward?: boolean }) {
  return (
    <svg width="32" height="32" viewBox="0 0 32 32" fill="none" aria-hidden="true">
      <path
        d="M6 17a10 10 0 1 0 10-10 10 10 0 0 0-7 3L5 13M5 6v7h7"
        transform={forward ? "translate(32 0) scale(-1 1)" : undefined}
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <text x="16" y="21" textAnchor="middle" fill="currentColor" fontSize="11" fontWeight="600">
        15
      </text>
    </svg>
  );
}

export default function LessonVisualPlayer({
  lesson,
  active,
  onBack,
}: {
  lesson: LessonDetail;
  active: boolean;
  onBack: () => void;
}) {
  const player = useLessonPlayerStore();
  const root = useRef<HTMLDivElement>(null);
  const assetCache = useRef(new Map<string, Blob>());
  const loadAsset = useCallback(async (path: string, signal: AbortSignal) => {
    const cached = assetCache.current.get(path);
    if (cached) return cached;
    const blob = await getVisualAsset(path, signal);
    if (!signal.aborted) assetCache.current.set(path, blob);
    return blob;
  }, []);
  const [data, setData] = useState<LessonVisualResponse | null>(null);
  const [error, setError] = useState("");
  const [controls, setControls] = useState(!matchMedia("(orientation: landscape)").matches);
  const [fullscreen, setFullscreen] = useState(false);
  const [landscape, setLandscape] = useState(matchMedia("(orientation: landscape)").matches);
  const [chat, setChat] = useState(false);
  const [captions, setCaptions] = useState(true);
  const [speedOpen, setSpeedOpen] = useState(false);
  const [speedPortal, setSpeedPortal] = useState<Element | null>(null);
  const speedAnchor = useRef<HTMLButtonElement | null>(null);
  const [retrying, setRetrying] = useState(false);
  const [interacting, setInteracting] = useState(false);
  const [revision, setRevision] = useState(0);
  const pointer = useRef<{ x: number; y: number } | null>(null);
  const showToast = useToastStore((s) => s.showToast);
  const manifest = data?.manifest;
  const scenes = manifest?.scenes ?? [];
  if (!active && (speedOpen || chat || interacting || fullscreen)) {
    setSpeedOpen(false);
    setChat(false);
    setInteracting(false);
    setFullscreen(false);
    setControls(true);
  }

  useEffect(() => {
    const media = matchMedia("(orientation: landscape)");
    const change = () => setLandscape(media.matches);
    media.addEventListener("change", change);
    return () => media.removeEventListener("change", change);
  }, []);

  useEffect(() => {
    const abort = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const fresh = await getLessonVisual(lesson.id, abort.signal);
        if (abort.signal.aborted) return;
        if (fresh.status === "ready")
          await storeVisual(lesson.id, lesson.lesson_date, fresh, !!lesson.listened_at);
        if (abort.signal.aborted) return;
        setData(fresh);
        setError("");
        if (!["ready", "failed", "cancelled", "not_requested"].includes(fresh.status))
          timer = setTimeout(() => void poll(), 3000);
      } catch {
        if (!abort.signal.aborted) {
          setError("图解加载失败，请重试");
          timer = setTimeout(() => void poll(), 5000);
        }
      }
    };
    const start = async () => {
      if (lesson.visual_status === "ready" && revision === 0) {
        const cached = await getCachedVisual(lesson.id, lesson.lesson_date);
        if (abort.signal.aborted) return;
        if (
          cached &&
          (!lesson.visual_revision || cached.manifest?.revision === lesson.visual_revision)
        ) {
          setData(cached);
          return;
        }
      }
      if (!abort.signal.aborted) void poll();
    };
    void start();
    return () => {
      abort.abort();
      clearTimeout(timer);
    };
  }, [
    lesson.id,
    lesson.lesson_date,
    lesson.listened_at,
    lesson.visual_status,
    lesson.visual_revision,
    revision,
  ]);

  useEffect(() => {
    const session = useLessonPlayerStore.getState();
    if (active && data?.status === "ready" && session.lessonId !== lesson.id)
      session.playLesson(lesson.id, lesson);
  }, [active, data?.status, lesson]);

  useEffect(() => {
    if (!active || !landscape || !controls || !player.isPlaying || chat || interacting || speedOpen)
      return;
    const timer = setTimeout(() => setControls(false), 3500);
    return () => clearTimeout(timer);
  }, [
    active,
    landscape,
    controls,
    player.isPlaying,
    chat,
    player.playbackRate,
    interacting,
    speedOpen,
  ]);

  const exitFullscreen = useCallback(async () => {
    await setLessonFullscreen(false).catch(() => undefined);
    setFullscreen(false);
    setControls(true);
  }, []);
  useEffect(() => {
    if (!active) return;
    return onBackPress(() => {
      if (fullscreen) {
        void exitFullscreen();
        return true;
      }
      return false;
    });
  }, [active, fullscreen, exitFullscreen]);
  useEffect(() => {
    if (!active) void setLessonFullscreen(false).catch(() => undefined);
  }, [active]);
  useEffect(() => {
    const change = () => {
      if (!document.fullscreenElement && !Capacitor.isNativePlatform()) {
        setFullscreen(false);
      }
    };
    document.addEventListener("fullscreenchange", change);
    return () => {
      document.removeEventListener("fullscreenchange", change);
      void setLessonFullscreen(false).catch(() => undefined);
    };
  }, []);

  const toggleFullscreen = async () => {
    if (fullscreen) return exitFullscreen();
    try {
      await setLessonFullscreen(true, root.current ?? undefined);
      setFullscreen(true);
      setControls(false);
    } catch {
      showToast("暂时无法进入全屏，可旋转设备查看");
    }
  };
  const retry = async () => {
    if (retrying) return;
    setRetrying(true);
    try {
      await retryLessonVisual(lesson.id);
      setData(null);
      setRevision((value) => value + 1);
    } catch (error) {
      showToast(error instanceof AppError ? error.detail : "重试失败，请稍后再试");
    } finally {
      setRetrying(false);
    }
  };
  const ready = data?.status === "ready" && scenes.length > 0;
  const visible = controls || !landscape || !ready || chat;
  const beat = [...(player.timeline ?? [])]
    .reverse()
    .find((item) => item.start <= player.currentTime && item.end >= player.currentTime);
  const spokenQuote =
    beat?.sentences.find(
      (item) => item.start <= player.currentTime && item.end >= player.currentTime,
    )?.text ??
    beat?.text ??
    "";
  const title = lesson.kp_titles?.join("、") || lesson.kp_title;
  return (
    <div
      ref={root}
      hidden={!active}
      inert={!active}
      style={active ? undefined : { display: "none" }}
      className={`lesson-player lesson-visual-player${fullscreen ? " is-fullscreen" : ""}${visible ? " has-controls" : ""}`}
    >
      <AIGeneratedNotice />
      <section className="lesson-visual-heading">
        <p>{lesson.outline_domain}</p>
        <h2>{title}</h2>
        <AIGeneratedNotice />
      </section>
      <div
        className="lesson-visual-stage"
        role="button"
        tabIndex={0}
        aria-label="显示或隐藏播放控制"
        onPointerDown={(event) => {
          pointer.current = { x: event.clientX, y: event.clientY };
        }}
        onPointerCancel={() => {
          pointer.current = null;
        }}
        onPointerUp={(event) => {
          const down = pointer.current;
          pointer.current = null;
          if (down && Math.hypot(event.clientX - down.x, event.clientY - down.y) < 8)
            setControls((value) => !value);
        }}
        onKeyDown={(event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            setControls((value) => !value);
          }
        }}
      >
        {ready ? (
          <LessonVisualBoard
            scenes={scenes}
            title={title}
            domain={lesson.outline_domain}
            active={active}
            loadAsset={loadAsset}
          />
        ) : (
          <div className="lesson-visual-wait" role="status">
            <strong>
              {data?.status === "failed"
                ? "图解未能完成"
                : data?.status === "cancelled"
                  ? "图解已停止"
                  : error || "图解准备中"}
            </strong>
            <p>{data?.error || data?.progress || "正在准备图解，完成后会自动显示。"}</p>
          </div>
        )}
      </div>
      <LessonCaptions timeline={player.timeline} enabled={captions} active={active} />
      <header className={`lesson-visual-top${visible ? "" : " is-hidden"}`} inert={!visible}>
        <PressButton
          aria-label="返回"
          onClick={() => {
            if (fullscreen) void exitFullscreen();
            else onBack();
          }}
        >
          <UIIcon name="back" />
        </PressButton>
        <span className="lesson-visual-app-title">轻松一课</span>
        <h1>{title}</h1>
      </header>
      <div className={`lesson-visual-utilities${visible ? "" : " is-hidden"}`} inert={!visible}>
        <PressButton
          className="lesson-visual-ask"
          aria-label="问一问"
          onClick={() => {
            player.pause();
            setChat(true);
            setControls(true);
          }}
        >
          <UIIcon name="sparkles" />
          问一问
        </PressButton>
      </div>
      <section
        className={`lesson-visual-transport${visible ? "" : " is-hidden"}`}
        aria-label="播放控制"
        inert={!visible}
        onPointerDown={() => {
          setControls(true);
          setInteracting(true);
        }}
        onPointerUp={() => setInteracting(false)}
        onPointerCancel={() => setInteracting(false)}
      >
        {!ready && (["failed", "cancelled"].includes(data?.status ?? "") || error) && (
          <PressButton disabled={retrying} onClick={() => void retry()}>
            重试图解
          </PressButton>
        )}
        <div className="lesson-visual-progress">
          <span>{time(player.currentTime)}</span>
          <input
            type="range"
            min="0"
            max={player.duration || 1}
            step=".1"
            value={Math.min(player.currentTime, player.duration || 1)}
            aria-label="播放进度"
            style={
              {
                "--lesson-progress": `${Math.min(100, (player.currentTime / (player.duration || 1)) * 100)}%`,
              } as CSSProperties
            }
            onChange={(event) => {
              player.seek(Number(event.target.value));
              setControls(true);
            }}
          />
          <span>{time(player.duration)}</span>
        </div>
        <div className="lesson-visual-actions">
          <span className="lesson-visual-elapsed">
            {time(player.currentTime)} <span>/</span> {time(player.duration)}
          </span>
          <PressButton
            className="lesson-speed-trigger"
            aria-label="播放速度"
            onClick={(event) => {
              speedAnchor.current = event.currentTarget;
              setSpeedPortal(event.currentTarget.closest(".lesson-visual-player"));
              setSpeedOpen(true);
            }}
          >
            {player.playbackRate}×
          </PressButton>
          <div className="lesson-visual-main-controls">
            <PressButton
              aria-label="后退15秒"
              disabled={!player.audioLoaded}
              onClick={() => player.seek(Math.max(0, (getPlayerTime() ?? player.currentTime) - 15))}
            >
              <SkipIcon />
            </PressButton>
            <PressButton
              className="lesson-visual-play"
              aria-label={player.audioError ? "重试播放" : player.isPlaying ? "暂停" : "播放"}
              disabled={player.audioLoading || (!player.audioLoaded && !player.audioError)}
              onClick={() => {
                if (player.audioError) player.playLesson(lesson.id, lesson);
                else void player.togglePlayPause();
                setControls(true);
              }}
            >
              {player.isPlaying ? <span className="lesson-visual-pause" /> : <UIIcon name="play" />}
            </PressButton>
            <PressButton
              aria-label="前进15秒"
              disabled={!player.audioLoaded}
              onClick={() =>
                player.seek(Math.min(player.duration, (getPlayerTime() ?? player.currentTime) + 15))
              }
            >
              <SkipIcon forward />
            </PressButton>
          </div>
          <PressButton
            className="lesson-caption-toggle"
            aria-label="字幕"
            aria-pressed={captions}
            onClick={() => setCaptions((value) => !value)}
          >
            <UIIcon name="captions" width="20" height="20" />
          </PressButton>
          <PressButton
            className="lesson-visual-fullscreen"
            aria-label={fullscreen ? "退出全屏" : "全屏观看"}
            onClick={() => void toggleFullscreen()}
          >
            <svg
              width="24"
              height="24"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.7"
              strokeLinecap="round"
              strokeLinejoin="round"
            >
              <path
                d={
                  fullscreen
                    ? "M3 9h6V3m12 12h-6v6M9 9 3 3m12 12 6 6"
                    : "M9 3H3v6m12 12h6v-6M3 3l6 6m12 12-6-6"
                }
              />
            </svg>
          </PressButton>
        </div>
        {player.audioError && (
          <p className="lesson-visual-error" role="alert">
            音频加载失败，请点重试
          </p>
        )}
      </section>
      {speedOpen && (
        <LessonSpeedPopover
          anchor={speedAnchor}
          value={player.playbackRate}
          portalRoot={speedPortal ?? undefined}
          onClose={() => setSpeedOpen(false)}
          onSelect={(rate) => {
            player.setPlaybackRate(rate);
            setSpeedOpen(false);
          }}
        />
      )}
      <LessonChatSheet
        lessonId={lesson.id}
        open={chat}
        onClose={() => setChat(false)}
        quote={spokenQuote}
      />
    </div>
  );
}
