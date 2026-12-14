import { useEffect, useReducer } from "react";
import { useParams, useNavigate } from "react-router-dom";

import { getKnowledgeGraph } from "@/services/knowledge-graph";
import type { KnowledgeGraph, KPGraphNode } from "@/types/knowledge-graph";
import PageLoading from "@/components/PageLoading";
import PageHeader from "@/components/PageHeader";
import AIGeneratedNotice from "@/components/common/AIGeneratedNotice";

const MASTERY_COLORS: Record<string, string> = {
  mastered: "var(--color-success)",
  partial: "var(--color-warning)",
  unknown: "#ef4444",
};

const MASTERY_LABELS: Record<string, string> = {
  mastered: "保持稳定",
  partial: "学习中",
  unknown: "未验证或需补学",
};

interface State {
  graph: KnowledgeGraph | null;
  loading: boolean;
  error: string | null;
  expanded: Set<number>;
  selected: KPGraphNode | null;
}

type Action =
  | { type: "loading" }
  | { type: "success"; graph: KnowledgeGraph }
  | { type: "error"; error: string }
  | { type: "toggle_chapter"; index: number }
  | { type: "select"; node: KPGraphNode | null };

function reducer(state: State, action: Action): State {
  switch (action.type) {
    case "loading":
      return { ...state, loading: true, error: null };
    case "success":
      return {
        ...state,
        graph: action.graph,
        loading: false,
        expanded: new Set(action.graph.chapters.map((ch) => ch.index)),
      };
    case "error":
      return { ...state, loading: false, error: action.error };
    case "toggle_chapter": {
      const next = new Set(state.expanded);
      if (next.has(action.index)) next.delete(action.index);
      else next.add(action.index);
      return { ...state, expanded: next };
    }
    case "select":
      return { ...state, selected: action.node };
  }
}

export default function KnowledgeGraphPage() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const [state, dispatch] = useReducer(reducer, {
    graph: null,
    loading: true,
    error: null,
    expanded: new Set<number>(),
    selected: null,
  });

  useEffect(() => {
    if (!id) return;
    let cancelled = false;
    dispatch({ type: "loading" });
    getKnowledgeGraph(id)
      .then((data) => {
        if (!cancelled) dispatch({ type: "success", graph: data });
      })
      .catch((e) => {
        if (!cancelled) dispatch({ type: "error", error: String(e) });
      });
    return () => {
      cancelled = true;
    };
  }, [id]);

  const { graph, loading, error, expanded, selected } = state;

  if (loading) {
    return (
      <div className="page">
        <PageLoading />
      </div>
    );
  }
  if (error || !graph) {
    return (
      <div className="page">
        <div className="error-banner">{error ?? "未找到"}</div>
      </div>
    );
  }

  const { kp_stats } = graph;
  const masteredPct =
    kp_stats.total > 0 ? Math.round((kp_stats.mastered / kp_stats.total) * 100) : 0;

  return (
    <div className="page knowledge-graph">
      <PageHeader
        title={graph.domain}
        extra={<span className={`outline-card-status ${graph.status}`}>{graph.status}</span>}
      />

      <div className="kg-overview">
        <div className="kg-overview-bar">
          <div className="kg-overview-fill mastered" style={{ width: `${masteredPct}%` }} />
        </div>
        <div className="kg-overview-labels">
          <span style={{ color: MASTERY_COLORS.mastered }}>保持稳定 {kp_stats.mastered}</span>
          <span style={{ color: MASTERY_COLORS.partial }}>学习中 {kp_stats.partial}</span>
          <span style={{ color: MASTERY_COLORS.unknown }}>未验证或需补学 {kp_stats.unknown}</span>
        </div>
      </div>

      <div className="kg-chapters">
        <AIGeneratedNotice />
        {graph.chapters.map((chapter) => {
          const isOpen = expanded.has(chapter.index);
          return (
            <div key={chapter.index} className="kg-chapter">
              <button
                type="button"
                className="kg-chapter-header"
                onClick={() => dispatch({ type: "toggle_chapter", index: chapter.index })}
              >
                <span className="kg-chapter-toggle">{isOpen ? "▼" : "▶"}</span>
                <span className="kg-chapter-title">{chapter.title}</span>
                <span className="kg-chapter-count">{chapter.children.length} 个知识点</span>
              </button>
              {isOpen && (
                <div className="kg-nodes">
                  {chapter.children.map((node) => (
                    <button
                      key={node.id}
                      type="button"
                      className={`kg-node mastery-${node.mastery_tag}${selected?.id === node.id ? " selected" : ""}`}
                      onClick={() =>
                        dispatch({
                          type: "select",
                          node: selected?.id === node.id ? null : node,
                        })
                      }
                    >
                      <span className="kg-node-dot" />
                      <span className="kg-node-title">{node.title}</span>
                    </button>
                  ))}
                  {chapter.children.length === 0 && <p className="kg-empty">暂无知识点</p>}
                </div>
              )}
            </div>
          );
        })}
      </div>

      {selected && (
        <div className="kg-detail-panel">
          <AIGeneratedNotice />
          <div className="kg-detail-header">
            <h3>{selected.title}</h3>
            <button
              type="button"
              className="kg-detail-close"
              onClick={() => dispatch({ type: "select", node: null })}
            >
              &times;
            </button>
          </div>
          {selected.description && <p className="kg-detail-desc">{selected.description}</p>}
          <div className="kg-detail-mastery">
            <span
              className="kg-mastery-tag"
              style={{ color: MASTERY_COLORS[selected.mastery_tag] }}
            >
              {MASTERY_LABELS[selected.mastery_tag]}
            </span>
          </div>
          {selected.stats ? (
            <div className="kg-stats-grid">
              <div className="kg-stat">
                <span className="kg-stat-value">{selected.stats.total_answered}</span>
                <span className="kg-stat-label">已答题</span>
              </div>
              <div className="kg-stat">
                <span className="kg-stat-value">
                  {Math.round(selected.stats.correct_rate * 100)}%
                </span>
                <span className="kg-stat-label">正确率</span>
              </div>
              <div className="kg-stat">
                <span className="kg-stat-value">
                  {selected.stats.latest_mastery != null
                    ? Math.round(selected.stats.latest_mastery)
                    : "-"}
                </span>
                <span className="kg-stat-label">掌握度</span>
              </div>
            </div>
          ) : (
            <p className="kg-no-stats">暂无答题记录</p>
          )}
          <button
            type="button"
            className="btn-secondary"
            onClick={() => navigate(`/history?kp_id=${selected.id}`)}
          >
            查看历史
          </button>
        </div>
      )}
    </div>
  );
}
