import type { FC } from "react";
import type { Session } from "@/types/session";
import SessionTopBar from "@/components/learning/SessionTopBar";
import { useSessionStore } from "@/stores/session";

interface Props {
  session: Session;
  /** 生成中的知识点标题 (轮询 pending 响应携带; 首题阻塞窗口拿不到, 为 null) */
  kpTitle?: string | null;
  error?: string | null;
  onExit: () => void;
}

const OPTION_ROWS = [0, 1, 2, 3];

interface SkeletonProps {
  kpTitle?: string | null;
}

export function QuestionSkeleton({ kpTitle }: SkeletonProps) {
  return (
    <div className="question-scroll">
      <div className="question-card question-skeleton" aria-busy="true" aria-label="题目生成中">
        {kpTitle ? (
          <div className="question-kp-tag">
            <span className="kp-tag-text">{kpTitle}</span>
          </div>
        ) : (
          <div className="skeleton-bar skeleton-kp-tag" />
        )}
        <div className="question-stem" aria-hidden="true">
          <div className="skeleton-bar skeleton-line" />
          <div className="skeleton-bar skeleton-line" />
          <div className="skeleton-bar skeleton-line" />
        </div>
        <div className="choice-options" aria-hidden="true">
          {OPTION_ROWS.map((i) => (
            <div className="choice-option skeleton-option" key={i}>
              <div className="skeleton-badge" />
              <div
                className="skeleton-bar skeleton-option-text"
                style={{ animationDelay: `${i * 0.15}s` }}
              />
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

/**
 * 出题加载界面: 题目卡骨架预览 + 进度/KP 上下文。
 *
 * 布局复用 answering 的类名结构 (page/session-top-row/question-scroll/question-card),
 * 真实题目到达时零布局跳变; 骨架行全部是 div, 无点击目标、无字符内容,
 * 脉冲动画本身即"进行中"的信号, 不再附加 spinner/文案行。
 * 组件随 step 切换自然重挂载。
 */
const QuestionLoading: FC<Props> = ({ session, kpTitle, error, onExit }) => {
  const index = session.current_index + 1;
  const total = Math.max(session.total_questions, 1);
  const streak = useSessionStore((s) => s.streak);

  return (
    <div className="page learning-session answering">
      {error && <div className="error-banner">{error}</div>}
      <SessionTopBar current={index} total={total} streak={streak} onExit={onExit} />
      <QuestionSkeleton kpTitle={kpTitle} />
    </div>
  );
};

export default QuestionLoading;
