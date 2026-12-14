export type DialogueStyle = "buddy" | "mentor";

export const DIALOGUE_STYLES = [
  { id: "buddy", name: "轻松讨论", description: "像朋友一样，一起理清思路", icon: "chat" },
  { id: "mentor", name: "深入追问", description: "层层追问，深入理解", icon: "sparkles" },
] as const;

/** The opening remains identical when the prepared scene becomes an active conversation. */
export function dialogueOpening(style: DialogueStyle): string {
  return style === "mentor"
    ? "这个知识点最关键的原理是什么？试着用自己的话解释一下。"
    : "说说你对这个知识点的理解，我们一起理清思路。";
}
