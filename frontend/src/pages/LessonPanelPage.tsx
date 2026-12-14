/**
 * Lesson Panel Page — 轻松一课管理页。
 *
 * 路由: /scenes/lessons
 * 包装 EasyLessonPanel 组件为独立页面。
 */

import type { FC } from "react";
import EasyLessonPanel from "@/components/EasyLessonPanel";

const LessonPanelPage: FC = () => {
  return (
    <div className="page sound-lesson-page">
      <EasyLessonPanel />
    </div>
  );
};

export default LessonPanelPage;
