import type { LearningMaterial, MaterialRole } from "@/services/learningMaterials";

export const isRunning = (m: LearningMaterial) =>
  m.status === "queued" || m.status === "processing";
export const roleLabel = (role: MaterialRole) => (role === "primary" ? "以此为准" : "补充参考");
export const statusLabel = (m: LearningMaterial) =>
  ({
    queued: "等待整理",
    processing: "整理中",
    review: "待审阅",
    failed: "整理未完成",
    cancelled: "已取消",
  })[m.status];
export const shortTitle = (title: string) => title.replace(/\.(pdf|docx|xlsx|txt)$/i, "");
