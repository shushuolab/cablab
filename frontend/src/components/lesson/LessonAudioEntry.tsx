import { usePressFeedback } from "@/hooks/usePressFeedback";
import AudioMotif from "./AudioMotif";
import UIIcon from "@/components/ui/UIIcon";
import LessonVisualThumbnail from "./LessonVisualThumbnail";

/** One accessible playback target, shared by the single-course and list layouts. */
export default function LessonAudioEntry({
  title,
  compact,
  active,
  duration,
  state,
  action,
  onPlay,
  illustrated = false,
  lessonId,
}: {
  title: string;
  compact: boolean;
  active: boolean;
  duration?: string;
  state: string;
  action: string;
  onPlay: () => void;
  illustrated?: boolean;
  lessonId?: string;
}) {
  const press = usePressFeedback();
  return (
    <button
      type="button"
      className={`sound-audio-entry${compact ? " sound-audio-entry--compact" : ""}${active ? " sound-audio-entry--active" : ""}${illustrated ? " lesson-visual-ready-card" : ""}`}
      {...press.props}
      aria-label={`${action}：${title}`}
      onClick={(event) => {
        if (!press.shouldCancel(event)) onPlay();
      }}
    >
      {illustrated && lessonId ? (
        <LessonVisualThumbnail lessonId={lessonId} />
      ) : illustrated ? (
        <span className="sound-reservation-icon">
          <UIIcon name="pen" />
        </span>
      ) : (
        <AudioMotif compact />
      )}
      <span className="sound-audio-copy">
        {illustrated && <span className="sound-tag">画着讲</span>}
        <strong>{title}</strong>
        <small>
          {duration && `${duration} · `}
          {state}
        </small>
      </span>
      <span className="sound-audio-play" aria-hidden="true">
        <UIIcon name={active && compact ? "next" : "play"} width="22" height="22" />
      </span>
      {!compact && <span className="sound-audio-action">{action}</span>}
    </button>
  );
}
