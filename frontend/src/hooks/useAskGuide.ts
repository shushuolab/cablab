import { useState } from "react";
import { completeGuide } from "@/stores/onboarding";
/** Shared by current results and history; focus is a real user action. */
export function useAskGuide() {
  const [entered, setEntered] = useState(false);
  return {
    entered,
    onEnter: () => {
      completeGuide("ask");
      setEntered(true);
    },
  };
}

export const ASK_PROMPTS = ["解释判分依据", "换个例子解释", "以后多出应用题"];
