import { useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useLessonPlayerStore } from "@/stores/lessonPlayer";
import { useMascotStore } from "@/stores/mascot";
import { useLessonPlayerCapsule } from "@/hooks/useLessonPlayerCapsule";
import { usePressFeedback as useCapsulePress } from "@/hooks/usePressFeedback";
import MascotArt from "@/components/home/MascotArt";

/** 全局播放入口：返回课堂、播放控制与关闭为独立触控目标。 */
export default function LessonPlayerCapsule() {
  const navigate = useNavigate();
  const visible = useLessonPlayerCapsule();
  const mascot = useMascotStore((s) => s.selected);
  const lessonId = useLessonPlayerStore((s) => s.lessonId);
  const title = useLessonPlayerStore((s) => s.lessonTitle);
  const isPlaying = useLessonPlayerStore((s) => s.isPlaying);
  const loading = useLessonPlayerStore((s) => s.audioLoading);
  const loaded = useLessonPlayerStore((s) => s.audioLoaded);
  const toggle = useLessonPlayerStore((s) => s.togglePlayPause);
  const stop = useLessonPlayerStore((s) => s.stop);
  const openPress = useCapsulePress();
  const togglePress = useCapsulePress();
  const closePress = useCapsulePress();
  const busy = useRef(false);
  const [pending, setPending] = useState(false);
  if (!visible) return null;

  const buffering = loading || !loaded;
  const state = buffering ? "缓冲中" : isPlaying ? "播放中" : "已暂停";
  return (
    <aside className="lesson-capsule" aria-label="轻松一课播放器" data-playing={isPlaying}>
      <button
        type="button"
        className="lesson-capsule-open"
        {...openPress.props}
        aria-label={`返回课堂播放：${title || "轻松一课"}`}
        onClick={(event) => {
          if (!openPress.shouldCancel(event)) navigate(`/scenes/lesson/${lessonId}`);
        }}
      >
        <span className="lesson-capsule-mascot" data-mascot={mascot} aria-hidden="true">
          <MascotArt variant={mascot} />
          <svg className="lesson-capsule-headphones" viewBox="0 0 64 64" fill="none">
            <path className="headphones-band" d="M12 34v-5a20 20 0 0 1 40 0v5" />
            <path className="headphones-highlight" d="M14 27a18 18 0 0 1 36 0" />
            <rect className="headphones-ear" x="8" y="28" width="9" height="16" rx="4" />
            <rect className="headphones-ear" x="47" y="28" width="9" height="16" rx="4" />
          </svg>
        </span>
        <span className="lesson-capsule-copy">
          <span className="lesson-capsule-title">{title || "轻松一课"}</span>
          <span className="lesson-capsule-state">
            <span className="lesson-capsule-wave" aria-hidden="true">
              <i />
              <i />
              <i />
            </span>
            内容由AI生成 · {state}
          </span>
        </span>
      </button>
      <button
        type="button"
        className="lesson-capsule-toggle"
        {...togglePress.props}
        aria-label={buffering ? "音频缓冲中" : isPlaying ? "暂停播放" : "继续播放"}
        disabled={buffering || pending}
        onClick={async (event) => {
          if (togglePress.shouldCancel(event) || busy.current) return;
          busy.current = true;
          setPending(true);
          try {
            await toggle();
          } finally {
            busy.current = false;
            setPending(false);
          }
        }}
      >
        {buffering ? (
          <span className="lesson-capsule-spinner" aria-hidden="true" />
        ) : (
          <svg viewBox="0 0 24 24" width="22" height="22" fill="currentColor" aria-hidden="true">
            <path d={isPlaying ? "M6 5h4v14H6zm8 0h4v14h-4z" : "M8 5v14l11-7z"} />
          </svg>
        )}
      </button>
      <button
        type="button"
        className="lesson-capsule-close"
        {...closePress.props}
        aria-label="停止播放并关闭"
        onClick={(event) => {
          if (!closePress.shouldCancel(event)) stop();
        }}
      >
        <svg viewBox="0 0 24 24" width="18" height="18" fill="none" aria-hidden="true">
          <path
            d="m6 6 12 12M18 6 6 18"
            stroke="currentColor"
            strokeWidth="1.8"
            strokeLinecap="round"
          />
        </svg>
      </button>
    </aside>
  );
}
