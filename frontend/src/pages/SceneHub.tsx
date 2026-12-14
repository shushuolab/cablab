import { completeGuide } from "@/stores/onboarding";
/**
 * Scene Hub page.
 *
 * Equal-weight entrances for 对答如流、轻松一课与针锋相对。
 * Shared brand color, with conversation and audio motifs.
 */

import { useState } from "react";
import { useNavigate } from "react-router-dom";
import type { FC } from "react";
import AudioMotif from "@/components/lesson/AudioMotif";
import MascotArt from "@/components/home/MascotArt";
import UIIcon from "@/components/ui/UIIcon";
import { usePressFeedback } from "@/hooks/usePressFeedback";
import { getWeakKp } from "@/services/outline";
import { useAuthStore } from "@/stores/auth";
import { useLessonStatus } from "@/hooks/useLessonStatus";
import { useToastStore } from "@/stores/toast";
import { TabBrandRow, TabPageHeading } from "@/components/TabPageHeader";

function ScenarioCard({
  title,
  subtitle,
  variant,
  onClick,
  loading = false,
  status,
  dataScene,
}: {
  title: string;
  subtitle: string;
  variant: "orbit" | "conversation" | "debate";
  onClick: () => void;
  loading?: boolean;
  status?: string;
  dataScene: "flow" | "lesson" | "debate";
}) {
  const press = usePressFeedback();
  return (
    <button
      type="button"
      className="sound-scene-card"
      data-scene={dataScene}
      {...press.props}
      disabled={loading}
      aria-busy={loading}
      onClick={(event) => {
        if (!press.shouldCancel(event)) onClick();
      }}
    >
      <span className="sound-scene-art">
        {variant === "debate" ? (
          <img
            className="debate-scene-motif"
            src="/images/debate/entrance-v2.png"
            alt=""
            width="108"
            height="114"
          />
        ) : variant === "conversation" ? (
          <span className="sound-companion-motif">
            <MascotArt />
          </span>
        ) : (
          <AudioMotif variant={variant} compact />
        )}
        {status && <span className="sound-scene-status">{status}</span>}
      </span>
      <span className="sound-scene-copy">
        <strong>{title}</strong>
        <span>{subtitle}</span>
      </span>
      <span className="sound-scene-arrow">
        <UIIcon name="arrow" width="19" height="19" />
      </span>
    </button>
  );
}

const SceneHub: FC = () => {
  const scope = useAuthStore((state) => state.user?.id ?? "anonymous");
  return <SceneHubContent key={scope} />;
};

function SceneHubContent() {
  const navigate = useNavigate();
  const showToast = useToastStore((s) => s.showToast);
  const [loadingFlow, setLoadingFlow] = useState(false);
  // 首屏从缓存读取，避免副标题闪烁
  const { data: lessonStatus } = useLessonStatus();

  const handleFlowClick = async () => {
    setLoadingFlow(true);
    try {
      const micStream = await navigator.mediaDevices.getUserMedia({ audio: true });
      micStream.getTracks().forEach((t) => t.stop());
    } catch (err) {
      console.error("getUserMedia error:", err);
      showToast("需要麦克风权限才能使用对答如流");
      setLoadingFlow(false);
      return;
    }
    try {
      const kp = await getWeakKp();
      if (!kp) {
        showToast("暂无可复习的知识点");
        setLoadingFlow(false);
        return;
      }
      completeGuide("voice");
      navigate("/scenes/flow/chat", { state: { weakKp: kp } });
    } catch {
      showToast("准备数据失败，请重试");
      setLoadingFlow(false);
    }
  };

  const unheardLessons =
    lessonStatus?.today_ready_lessons.filter((lesson) => !lesson.listened) ?? [];
  const lessonSubtitle =
    lessonStatus?.status === "preparing"
      ? (lessonStatus.preparing_sections_finalized ?? 0) >= 1
        ? "首节可收听"
        : "课堂准备中"
      : unheardLessons.length
        ? `${unheardLessons.length} 堂课可收听`
        : lessonStatus?.reservations.some(
              (item) => item.status === "pending" || item.status === "generating",
            )
          ? "收听已安排"
          : undefined;

  return (
    <div className="page scene-hub sound-scenes">
      <TabBrandRow />
      <TabPageHeading title="学习场景" subtitle="围绕正在学的知识，换一种方式巩固。" />
      <div className="sound-scene-list">
        <ScenarioCard
          title="对答如流"
          subtitle="围绕知识点，展开语音讨论"
          variant="conversation"
          loading={loadingFlow}
          status={loadingFlow ? "正在准备…" : undefined}
          dataScene="flow"
          onClick={handleFlowClick}
        />
        <ScenarioCard
          title="轻松一课"
          subtitle="把知识点，变成音频讲解"
          variant="orbit"
          status={lessonSubtitle}
          dataScene="lesson"
          onClick={() => navigate("/scenes/lessons")}
        />
        <ScenarioCard
          title="针锋相对"
          subtitle="选择立场，在交锋中加深理解"
          variant="debate"
          dataScene="debate"
          onClick={() => navigate("/scenes/debate")}
        />
      </div>
    </div>
  );
}

export default SceneHub;
