import GuideHint from "@/components/onboarding/GuideHint";
import { completeGuide } from "@/stores/onboarding";
/**
 * Knowledge selection page for 对答如流 scenario.
 *
 * Lists available outlines (knowledge) so the user can pick one
 * to start a conversational tutoring session.
 */

import { useEffect, useState } from "react";
import type { FC } from "react";
import { useNavigate } from "react-router-dom";
import { listOutlines } from "@/services/outline";
import type { OutlineSummary } from "@/types/outline";
import PageLoading from "@/components/PageLoading";
import PageHeader from "@/components/PageHeader";

const SceneKnowledgeSelect: FC = () => {
  const navigate = useNavigate();
  const [outlines, setOutlines] = useState<OutlineSummary[]>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    async function load() {
      try {
        const data = await listOutlines();
        if (!cancelled) {
          setOutlines(data.filter((o) => o.status === "active"));
        }
      } catch {
        // ignore
      } finally {
        if (!cancelled) setLoading(false);
      }
    }
    void load();
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <div className="page scene-knowledge-select">
      <PageHeader title="选择知识" onBack={() => navigate("/scenes")} />
      <p className="scene-knowledge-subtitle">选择一项你想深入探讨的知识领域</p>

      <GuideHint id="voice" title="对答如流" enabled={!loading}>
        选择学习目标，围绕其中的知识点展开对话；讨论内容会逐步汇入学习小结。
      </GuideHint>
      {loading && <PageLoading />}

      {!loading && outlines.length === 0 && (
        <div className="scene-knowledge-empty">
          <p>暂无知识，先去首页创建一个吧</p>
          <button type="button" className="btn-primary" onClick={() => navigate("/")}>
            前往首页
          </button>
        </div>
      )}

      {!loading && outlines.length > 0 && (
        <div className="scene-knowledge-list">
          {outlines.map((outline) => (
            <button
              key={outline.id}
              type="button"
              className="scene-knowledge-card"
              onClick={() => {
                completeGuide("voice");
                navigate(`/scenes/flow/${outline.id}/chat`);
              }}
            >
              <div className="scene-knowledge-card-domain">{outline.domain}</div>
              <div className="scene-knowledge-card-meta">
                {outline.kp_stats.total} 个知识点 ·{" "}
                {outline.kp_stats.mastered > 0
                  ? `已掌握 ${outline.kp_stats.mastered} 个`
                  : "待探索"}
              </div>
              <div className="scene-knowledge-card-arrow">›</div>
            </button>
          ))}
        </div>
      )}
    </div>
  );
};

export default SceneKnowledgeSelect;
