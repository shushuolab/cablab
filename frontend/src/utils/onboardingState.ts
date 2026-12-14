/** Guide identities and scheduling rules; first-use marks belong to firstRun.ts. */
export const GUIDE_IDS = [
  "preferences",
  "kp-requirements",
  "show-card",
  "return-question",
  "card-chat",
  "ask",
  "ask-requirements",
  "next",
  "voice",
  "lessons",
  "player",
  "goal-conversation",
  "summary-entry",
  "summary",
] as const;
export type GuideId = (typeof GUIDE_IDS)[number];
export const GUIDE_KEYS: Record<GuideId, string> = {
  preferences: "feature:guided_outline_prefs",
  "kp-requirements": "feature:onboarding_kp_requirements",
  "show-card": "feature:onboarding_show_card",
  "return-question": "feature:onboarding_return_question",
  "card-chat": "feature:onboarding_card_chat",
  ask: "feature:dispute_intro",
  "ask-requirements": "feature:onboarding_ask_requirements",
  // Button navigation in older versions does not establish swipe discovery.
  next: "feature:onboarding_swipe_next",
  voice: "feature:onboarding_voice",
  lessons: "feature:onboarding_lessons",
  player: "feature:onboarding_player",
  "goal-conversation": "feature:onboarding_goal_conversation",
  "summary-entry": "feature:onboarding_summary_entry",
  summary: "feature:onboarding_summary",
};
export interface GuideCandidate {
  token: string;
  id: GuideId;
  route: string;
  priority: number;
  floating: boolean;
  group?: string;
}
export function chooseCandidate(
  candidates: GuideCandidate[],
  handled: readonly GuideId[],
  route: string,
  blocked: boolean,
  availableAt: number,
  now: number,
  usedGroups: readonly string[],
): GuideCandidate | null {
  if (blocked || now < availableAt) return null;
  return (
    candidates
      .filter(
        (c) =>
          c.route === route &&
          !handled.includes(c.id) &&
          (!c.floating ||
            !c.group ||
            !usedGroups.some(
              (g) => g.startsWith(`${c.group}::`) && g !== `${c.group}::${c.token}`,
            )),
      )
      .sort((a, b) => b.priority - a.priority || a.token.localeCompare(b.token))[0] ?? null
  );
}
