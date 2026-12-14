import { useAuthStore } from "@/stores/auth";

export function goalMemoryKey(ownerId: string, part: string): string {
  return `cablab_goal_memory:${useAuthStore.getState().user?.id ?? "anonymous"}:${ownerId}:${part}`;
}

export function readGoalMemory<T>(key: string, fallback: T): T {
  try {
    const saved = localStorage.getItem(key);
    return saved ? (JSON.parse(saved) as T) : fallback;
  } catch {
    return fallback;
  }
}

export function writeGoalMemory(key: string, value: unknown) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    /* Storage may be unavailable. */
  }
}

export function clearGoalMemory(ownerId: string) {
  const prefix = goalMemoryKey(ownerId, "");
  try {
    Object.keys(localStorage)
      .filter((key) => key.startsWith(prefix))
      .forEach((key) => localStorage.removeItem(key));
  } catch {
    /* Storage may be unavailable. */
  }
}
