import { useEffect } from "react";
import { useCachedRefresh } from "@/hooks/useCachedRefresh";
import {
  getLessonStatus,
  LESSON_COMPLETED_EVENT,
  LESSON_PREPARATION_STOPPED_EVENT,
} from "@/services/easyLesson";
import { useAuthStore } from "@/stores/auth";

/** 场景入口和课堂页共用状态缓存与请求去重。 */
export function useLessonStatus() {
  const scope = useAuthStore((state) => state.user?.id ?? "anonymous");
  const result = useCachedRefresh({
    namespace: "lesson-status",
    version: 1,
    scope,
    fetcher: getLessonStatus,
    sameLocalDay: true,
  });
  const refresh = result.refresh;
  useEffect(() => {
    const completed = () => void refresh();
    window.addEventListener(LESSON_COMPLETED_EVENT, completed);
    window.addEventListener(LESSON_PREPARATION_STOPPED_EVENT, completed);
    return () => {
      window.removeEventListener(LESSON_COMPLETED_EVENT, completed);
      window.removeEventListener(LESSON_PREPARATION_STOPPED_EVENT, completed);
    };
  }, [refresh]);
  return result;
}
