import type { GuideId } from "./onboardingState";
import type { GuideIconName } from "@/components/onboarding/GuideIcon";
export function iconForGuide(id: GuideId): GuideIconName {
  if (["show-card", "return-question", "kp-requirements"].includes(id)) return "cards";
  if (["ask", "ask-requirements", "card-chat", "voice", "goal-conversation"].includes(id))
    return "chat";
  if (["lessons", "player"].includes(id)) return "audio";
  if (["summary", "summary-entry"].includes(id)) return "memory";
  return "path";
}
