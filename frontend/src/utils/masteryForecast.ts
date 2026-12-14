import type { MasteryForecast } from "@/types/mastery";

export function masteryNumber(value: number): string {
  return Number(value.toFixed(1)).toString();
}

export function forecastText(forecast?: MasteryForecast | null): string {
  if (!forecast) return "隔天独立作答，验证记忆";
  if (forecast.source === "daily") {
    if (forecast.kind === "improve") {
      return `今日剩余 ${forecast.questions} 题独立答对，预计达 ${masteryNumber(forecast.strength ?? 0)}%`;
    }
    return forecast.kind === "not_scheduled"
      ? "今日剩余任务未包含此内容"
      : "完成今日练习，为后续验证做准备";
  }
  switch (forecast.kind) {
    case "improve":
      return `再独立答对 ${forecast.questions} 题，预计达 ${masteryNumber(forecast.strength ?? 0)}%`;
    case "tomorrow":
      return "明天独立作答，可验证记忆";
    case "coverage":
      return "继续练习，为隔天验证做准备";
    case "resume":
      return "上次复习尚未完成，可以接着学";
    case "unstarted":
      return "开始学习，逐步积累掌握度";
    default:
      return "按时复习，让记忆保持稳定";
  }
}
