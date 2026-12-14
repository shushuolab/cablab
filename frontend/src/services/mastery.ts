import api from "./api";
import type { MasteryDashboard } from "@/types/mastery";

/** 掌握页 dashboard:记忆状态三档 / 保持率序列 / 里程碑。 */
export async function fetchMastery(): Promise<MasteryDashboard> {
  return api.get("stats/mastery").json<MasteryDashboard>();
}
