import { useLocation } from "react-router-dom";
import { useLessonPlayerStore } from "@/stores/lessonPlayer";

/** 全局播放胶囊：离开播放页时显示，暂停保留，播完或失败收起。 */
export function useLessonPlayerCapsule(): boolean {
  const { pathname } = useLocation();
  const active = useLessonPlayerStore(
    (s) => s.lessonId !== null && !s.playbackEnded && !s.audioError,
  );
  return (
    active &&
    !pathname.startsWith("/scenes/lesson/") &&
    pathname !== "/scenes/flow/chat" &&
    !pathname.startsWith("/scenes/debate")
  );
}
