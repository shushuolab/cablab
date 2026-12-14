import type { OutlineWithPlan } from "@/types/home";

/** 上次选择优先于学习推荐，包括今天已经学完或暂时加载失败的目标。 */
export function resolveCurrentGoal(outlines: OutlineWithPlan[], selected: string | null) {
  return (
    outlines.find((item) => item.outline.id === selected) ??
    outlines.find((item) => !item.loadError && item.pendingCount > 0) ??
    outlines[0]
  );
}

/** 首页显示选择仅保存在当前设备；不改服务端 active_outline 的业务语义。 */
export function readCurrentGoal(userId: string): string | null {
  try {
    return localStorage.getItem(`cablab_current_goal:${userId}`);
  } catch {
    return null;
  }
}
export function rememberCurrentGoal(userId: string, goalId: string): void {
  try {
    localStorage.setItem(`cablab_current_goal:${userId}`, goalId);
  } catch {
    /* 存储受限时仍可在本次页面内选择。 */
  }
}
