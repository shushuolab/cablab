import { useEffect, useState } from "react";
import type { FC } from "react";
import { useParams, useNavigate } from "react-router-dom";

import type { HistoryItem } from "@/types/stats";
import { getHistoryDetail, toggleBookmark } from "@/services/history";
import { formatQuestionAnswer, interactiveTypes } from "@/utils/questionAnswers";
import InteractiveAnswer from "@/components/learning/InteractiveAnswer";
import type { Question } from "@/types/session";
import MarkdownText from "@/components/MarkdownText";
import StarIcon from "@/components/StarIcon";
import PageLoading from "@/components/PageLoading";
import PageHeader from "@/components/PageHeader";
import QuestionMaterial from "@/components/learning/QuestionMaterial";
import AIGeneratedNotice from "@/components/common/AIGeneratedNotice";

const verdictLabels: Record<string, string> = {
  ai_correct: "正确",
  ai_incorrect: "错误",
  user_correct: "用户强制正确",
  gave_up: "不知道",
  pending: "待定",
};

const typeLabels: Record<string, string> = {
  choice_single: "单选",
  true_false: "判断",
  sequence: "顺序重建",
  locate_correct: "定位纠错",
  classification: "归类整理",
  choice_multi: "多选",
  fill_blank: "填空",
  short_answer: "简答",
};

const HistoryDetail: FC = () => {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();

  const [item, setItem] = useState<HistoryItem | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    if (!id) return;
    let cancelled = false;

    async function load() {
      if (!id) return;
      try {
        const data = await getHistoryDetail(id);
        if (!cancelled) {
          setItem(data);
        }
      } catch {
        // ignore
      } finally {
        if (!cancelled) {
          setLoading(false);
        }
      }
    }

    void load();
    return () => {
      cancelled = true;
    };
  }, [id]);

  const handleToggleBookmark = async () => {
    if (!item) return;
    try {
      const result = await toggleBookmark(item.question_id);
      setItem((prev) => (prev ? { ...prev, is_bookmarked: result.is_bookmarked } : prev));
    } catch {
      // ignore
    }
  };

  if (loading) {
    return (
      <div className="page history">
        <PageHeader title="题目详情" />
        <PageLoading />
      </div>
    );
  }

  if (!item) {
    return (
      <div className="page history">
        <PageHeader title="题目详情" />
        <p className="empty-text">记录不存在。</p>
      </div>
    );
  }

  return (
    <div className="page history">
      <PageHeader title="题目详情" />

      <div className="history-detail-card">
        <AIGeneratedNotice />
        <div className="history-detail-header">
          <div className="history-detail-meta">
            <span className="history-kp">{item.kp_title}</span>
            <span className="history-domain">{item.outline_domain}</span>
          </div>
          <div className="history-detail-badges">
            <span className={`verdict-badge ${item.final_verdict}`}>
              {verdictLabels[item.final_verdict] ?? item.final_verdict}
            </span>
            <span className="history-type">
              {typeLabels[item.question_type] ?? item.question_type}
            </span>
          </div>
        </div>

        <div className="history-question-full">
          <QuestionMaterial key={item.question_id} content={item.question_content} />
          {interactiveTypes.has(item.question_type as Question["type"]) && (
            <InteractiveAnswer
              key={item.question_id}
              question={
                {
                  question_id: item.question_id,
                  type: item.question_type,
                  content: item.question_content,
                } as Question
              }
              sessionId="history"
              userId="history"
              disabled
              reveal={{ answer: item.user_answer, standard: item.standard_answer }}
            />
          )}
          {item.question_content.options?.map((opt) => (
            <div key={opt.label} className="history-option">
              <span className="option-label">{opt.label}.</span>
              <MarkdownText content={opt.text} className="md-inline" />
            </div>
          ))}
        </div>

        <div className="history-answer-section">
          <div className="answer-row">
            <span className="answer-label">你的答案：</span>
            <span className="answer-value">
              {item.is_give_up
                ? "不知道"
                : formatQuestionAnswer(item.question_type, item.question_content, item.user_answer)}
            </span>
          </div>
          {item.ai_grading && (
            <div className="answer-row">
              <span className="answer-label">结果：</span>
              <span className={`answer-value ${item.ai_grading.correct ? "correct" : "incorrect"}`}>
                {item.ai_grading.correct ? "正确" : "错误"}
              </span>
            </div>
          )}
          {item.learning_result && (
            <div className="answer-row">
              <span className="answer-label">本次学习：</span>
              <span className="answer-value">{item.learning_result.stage_label}</span>
            </div>
          )}
        </div>

        {item.ai_grading?.explanation && (
          <div className="history-explanation">
            <MarkdownText content={item.ai_grading.explanation} />
          </div>
        )}

        <div className="history-detail-footer">
          <div className="history-detail-actions-left">
            <button
              type="button"
              className={`bookmark-btn${item.is_bookmarked ? " active" : ""}`}
              onClick={() => void handleToggleBookmark()}
              title={item.is_bookmarked ? "取消收藏" : "收藏"}
            >
              <StarIcon filled={item.is_bookmarked} size={18} />
            </button>
            <button
              type="button"
              className="btn-sm"
              onClick={() => navigate(`/history/${item.response_id}/ask`)}
            >
              问一问
            </button>
          </div>
          <span className="history-date">
            {new Date(item.answered_at).toLocaleDateString("zh-CN")}
          </span>
        </div>
      </div>
    </div>
  );
};

export default HistoryDetail;
