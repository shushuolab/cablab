import { useCallback, useState } from "react";
import { getOutline, listOutlines } from "@/services/outline";
import type { Outline, OutlineSummary } from "@/types/outline";
import { useAuthStore } from "@/stores/auth";
import { readCurrentGoal } from "@/utils/currentGoal";
import { useCachedRefresh } from "@/hooks/useCachedRefresh";

interface LessonTargets {
  requestedId: string;
  targets: OutlineSummary[];
  outline: Outline | null;
}

/** 缓存目标列表和当前目标详情，避免重返课堂时先隐藏目标再显示。 */
export function useLessonTargets() {
  const userId = useAuthStore((state) => state.user?.id ?? "anonymous");
  const [selected, setSelected] = useState("");
  const fetcher = useCallback(async (): Promise<LessonTargets> => {
    const targets = (await listOutlines()).filter((item) => item.status === "active");
    if (selected && !targets.some((item) => item.id === selected)) {
      throw new Error("学习目标已暂停或不存在");
    }
    const preferred = selected || readCurrentGoal(userId);
    const id = targets.find((item) => item.id === preferred)?.id ?? targets[0]?.id;
    return {
      requestedId: selected,
      targets,
      outline: id ? await getOutline(id) : null,
    };
  }, [selected, userId]);
  const { data, loading, error, refresh } = useCachedRefresh<LessonTargets>({
    namespace: "lesson-targets",
    version: 1,
    scope: `${userId}:${selected}`,
    fetcher,
    sameLocalDay: true,
  });
  // 切换目标期间不能把上一目标的知识点提交给新目标。
  const current = data?.requestedId === selected ? data : null;
  const select = useCallback((id: string) => setSelected(id), []);
  const retry = useCallback(() => void refresh(), [refresh]);
  return {
    targets: current?.targets ?? data?.targets ?? [],
    outline: current?.outline ?? null,
    selectedId: current?.outline?.id ?? selected,
    select,
    loading: loading || (!current && !error),
    error,
    retry,
  };
}
