import api from "./api";
import type { UserSettings } from "@/types/plan";

export async function getUserSettings(): Promise<UserSettings> {
  return api.get("settings").json<UserSettings>();
}

export async function setActiveOutline(outlineId: string | null): Promise<UserSettings> {
  return api
    .put("settings/active-outline", { json: { outline_id: outlineId } })
    .json<UserSettings>();
}
