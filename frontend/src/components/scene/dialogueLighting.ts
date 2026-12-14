export type DialoguePeriod = "morning" | "day" | "night";

/** Use the phone's local wall clock, including its current time zone. */
export function dialoguePeriodAt(date = new Date()): DialoguePeriod {
  const hour = date.getHours();
  if (hour >= 6 && hour < 11) return "morning";
  if (hour >= 11 && hour < 18) return "day";
  return "night";
}

export const DIALOGUE_LIGHTING = {
  morning: {
    background: "/images/dialogue/cafe.webp",
    keyColor: "#fff4e1",
    sheenColor: "#fff6e8",
    azimuth: 225,
    elevation: 52,
    diffuse: 0.65,
    ambient: 0.5,
    sheen: 0.16,
    fill: 0,
  },
  day: {
    background: "/images/dialogue/cafe-day.webp",
    keyColor: "#f4f8ff",
    sheenColor: "#ffffff",
    azimuth: 240,
    elevation: 72,
    diffuse: 0.68,
    ambient: 0.54,
    sheen: 0.12,
    fill: 0,
  },
  night: {
    background: "/images/dialogue/cafe-night.webp",
    keyColor: "#ffd39a",
    sheenColor: "#ffe1ac",
    azimuth: 315,
    elevation: 52,
    diffuse: 0.62,
    ambient: 0.38,
    sheen: 0.28,
    fill: 0.26,
  },
} as const;
