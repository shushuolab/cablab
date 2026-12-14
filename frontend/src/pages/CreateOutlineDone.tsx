import { useEffect, useRef } from "react";
import { useNavigate } from "react-router-dom";

import PageHeader from "@/components/PageHeader";
import UIIcon from "@/components/ui/UIIcon";
import { useAuthStore } from "@/stores/auth";
import { rememberCurrentGoal } from "@/utils/currentGoal";
import { useGuidedOutlineStore } from "@/stores/guidedOutline";

export default function CreateOutlineDone() {
  const navigate = useNavigate();
  const commitResult = useGuidedOutlineStore((s) => s.commitResult);
  const reset = useGuidedOutlineStore((s) => s.reset);
  const outline = commitResult?.outline ?? null;
  const plan = commitResult?.plan ?? null;
  const userId = useAuthStore((s) => s.user?.id);
  useEffect(() => {
    if (outline && userId) rememberCurrentGoal(userId, outline.id);
  }, [outline, userId]);

  // Guard: need a commit result. Only check once on mount so that the button
  // handler (reset() + navigate) doesn't race with this redirect after the
  // user intentionally finishes the guided flow.
  const hasCheckedRef = useRef(false);
  useEffect(() => {
    if (hasCheckedRef.current) return;
    hasCheckedRef.current = true;
    if (!outline) {
      navigate("/outlines/new", { replace: true });
    }
  }, [outline, navigate]);

  if (!outline) return null;

  // Capture the plan id before reset() clears the guided-flow state.
  const planId = plan?.id ?? null;

  return (
    <div className="page home-created">
      <PageHeader
        title="创建目标"
        onBack={() => {
          reset();
          navigate("/", { replace: true });
        }}
      />
      <div className="created-content">
        <div className="created-result">
          <div className="done-icon">
            <UIIcon name="check" width="40" height="40" />
          </div>
          <h2>创建成功</h2>
          <p className="done-hint">学习目标已就绪</p>
        </div>
        <div className="done-summary">
          <span className="home-goal-icon">
            <UIIcon name="book" width="28" height="28" />
          </span>
          <div className="done-summary-copy">
            <strong>{outline.domain}</strong>
            <p>
              <UIIcon name="file" width="16" height="16" />
              {outline.knowledge_points.length} 个知识点
            </p>
            {plan && (
              <div className="done-plan-info">
                <span>{plan.daily_minutes} 分钟/天</span>
                <span>·</span>
                <span>首次安排 {plan.initial_question_count ?? plan.total_questions} 题</span>
                <span className="done-estimate">后续题量会按学习情况自动调整</span>
                {plan.estimated_completion_date && (
                  <span className="done-estimate">预计 {plan.estimated_completion_date} 完成</span>
                )}
              </div>
            )}
          </div>
        </div>
        <div className="done-learning-mode">
          <strong>学习方式</strong>
          <p>
            {outline.learning_mode === "knowledge_first"
              ? "先学后练 · 优先展示知识卡片"
              : "先练后学 · 优先展示题目卡片"}
          </p>
        </div>
        <div className="done-actions">
          {planId && (
            <button
              type="button"
              className="btn-primary"
              onClick={() => {
                reset();
                // Replace-to-home first, then push /learn: back from the session
                // lands on Home (same history stack as Home's own 开始学习 entry)
                // instead of the creation flow.
                navigate("/", { replace: true });
                navigate(`/learn?plan_id=${planId}&auto_start=1`);
              }}
            >
              开始学习 <UIIcon name="arrow" width="20" height="20" />
            </button>
          )}
          <button
            type="button"
            className={planId ? "btn-secondary" : "btn-primary"}
            onClick={() => {
              reset();
              navigate("/", { replace: true });
            }}
          >
            返回首页
          </button>
        </div>
      </div>
    </div>
  );
}
