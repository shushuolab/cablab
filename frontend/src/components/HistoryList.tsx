import { useEffect, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import type { HistoryItem } from "@/types/stats";
import { listHistory, toggleBookmark } from "@/services/history";
import { useToastStore } from "@/stores/toast";
import StarIcon from "@/components/StarIcon";
import DateFilter from "@/components/DateFilter";
import { markdownToPlainText } from "@/utils/markdown";
import PageHeader from "@/components/PageHeader";
import PressButton from "@/components/ui/PressButton";
import StateView from "@/components/ui/StateView";
import UIIcon from "@/components/ui/UIIcon";
import AIGeneratedNotice from "@/components/common/AIGeneratedNotice";

const verdictLabels: Record<string, string> = {
  ai_correct: "正确",
  ai_incorrect: "错误",
  user_correct: "已更正",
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
const filters = [
  ["", "全部"],
  ["ai_correct", "正确"],
  ["ai_incorrect", "错误"],
  ["gave_up", "不知道"],
] as const;
const LIMIT = 20;

function dayLabel(value: string) {
  const date = new Date(value);
  const today = new Date();
  const yesterday = new Date(today);
  yesterday.setDate(today.getDate() - 1);
  if (date.toDateString() === today.toDateString()) return "今天";
  if (date.toDateString() === yesterday.toDateString()) return "昨天";
  return date.toLocaleDateString("zh-CN", { year: "numeric", month: "long", day: "numeric" });
}

export default function HistoryList({
  title,
  emptyText,
  sessionId,
  bookmarks = false,
}: {
  title: string;
  emptyText: string;
  sessionId?: string;
  bookmarks?: boolean;
}) {
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const keyword = params.get("keyword") ?? "";
  const verdict = params.get("verdict") ?? "";
  const dateFrom = sessionId ? "" : (params.get("date_from") ?? "");
  const dateTo = sessionId ? "" : (params.get("date_to") ?? "");
  const kpId = params.get("kp_id") ?? "";
  const [draft, setDraft] = useState({ keyword, value: keyword });
  const input = draft.keyword === keyword ? draft.value : keyword;
  const setInput = (value: string) => setDraft({ keyword, value });
  const [data, setData] = useState<{
    key: string;
    items: HistoryItem[];
    total: number;
    next: number;
  } | null>(null);
  const [settled, setSettled] = useState<{ key: string; error: boolean } | null>(null);
  const [retry, setRetry] = useState(0);
  const [page, setPage] = useState({ key: "", offset: 0 });
  const [pending, setPending] = useState<Set<string>>(new Set());
  const bookmarkLock = useRef(new Set<string>());
  const pageLock = useRef(false);
  const sentinel = useRef<HTMLDivElement>(null);
  const key = JSON.stringify([sessionId, bookmarks, keyword, verdict, dateFrom, dateTo, kpId]);
  // A new filter scope always starts at the first page, including revisiting an earlier scope.
  if (page.key !== key) setPage({ key, offset: 0 });
  const offset = page.key === key ? page.offset : 0;
  const requestKey = JSON.stringify([key, offset, retry]);
  const loading = settled?.key !== requestKey;
  const error = settled?.key === requestKey && settled?.error === true;
  const current = data?.key === key ? data : null;
  const items = current?.items ?? [];
  const hasMore = !!current && current.next < current.total;
  const initialLoading = !current && (loading || !error);

  function updateParams(values: Record<string, string>) {
    setParams(
      (previous) => {
        const next = new URLSearchParams(previous);
        for (const [name, value] of Object.entries(values)) {
          if (value) next.set(name, value);
          else next.delete(name);
        }
        return next;
      },
      { replace: true },
    );
  }

  useEffect(() => {
    if (input === keyword) return;
    const timer = setTimeout(() => {
      setParams(
        (previous) => {
          const next = new URLSearchParams(previous);
          if (input.trim()) next.set("keyword", input.trim());
          else next.delete("keyword");
          return next;
        },
        { replace: true },
      );
    }, 300);
    return () => clearTimeout(timer);
  }, [input, keyword, setParams]);

  useEffect(() => {
    let cancelled = false;
    pageLock.current = true;
    void listHistory({
      session_id: sessionId,
      is_bookmarked: bookmarks ? true : undefined,
      kp_id: kpId || undefined,
      keyword: keyword || undefined,
      verdict: verdict || undefined,
      date_from: dateFrom || undefined,
      date_to: dateTo || undefined,
      offset,
      limit: LIMIT,
      sort_desc: true,
    })
      .then((result) => {
        if (cancelled) return;
        setSettled({ key: requestKey, error: false });
        setData((previous) => ({
          key,
          items:
            offset && previous?.key === key
              ? [
                  ...new Map(
                    [...previous.items, ...result.items].map((item) => [item.response_id, item]),
                  ).values(),
                ]
              : result.items,
          total: result.total,
          next: offset + LIMIT,
        }));
      })
      .catch(() => {
        if (!cancelled) setSettled({ key: requestKey, error: true });
      })
      .finally(() => {
        if (!cancelled) {
          pageLock.current = false;
        }
      });
    return () => {
      cancelled = true;
    };
  }, [
    key,
    sessionId,
    bookmarks,
    kpId,
    keyword,
    verdict,
    dateFrom,
    dateTo,
    offset,
    retry,
    requestKey,
  ]);

  useEffect(() => {
    const node = sentinel.current;
    if (!node || !hasMore || loading || error) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries[0]?.isIntersecting && !pageLock.current && current) {
          pageLock.current = true;
          setPage({ key, offset: current.next });
        }
      },
      { rootMargin: "160px" },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [hasMore, loading, error, current, key]);

  async function handleBookmark(item: HistoryItem) {
    if (bookmarkLock.current.has(item.question_id)) return;
    bookmarkLock.current.add(item.question_id);
    setPending(new Set(bookmarkLock.current));
    try {
      const result = await toggleBookmark(item.question_id);
      setData((previous) => {
        if (!previous || previous.key !== key) return previous;
        const remove = bookmarks && !result.is_bookmarked;
        const removed = remove
          ? previous.items.filter((entry) => entry.question_id === item.question_id).length
          : 0;
        return {
          ...previous,
          items: remove
            ? previous.items.filter((entry) => entry.question_id !== item.question_id)
            : previous.items.map((entry) =>
                entry.question_id === item.question_id
                  ? { ...entry, is_bookmarked: result.is_bookmarked }
                  : entry,
              ),
          total: Math.max(0, previous.total - removed),
          next: Math.max(0, previous.next - removed),
        };
      });
      useToastStore.getState().showToast(result.is_bookmarked ? "已收藏" : "已取消收藏");
    } catch {
      useToastStore.getState().showToast("操作失败，请重试");
    } finally {
      bookmarkLock.current.delete(item.question_id);
      setPending(new Set(bookmarkLock.current));
    }
  }

  const groups = new Map<string, HistoryItem[]>();
  for (const item of items) {
    const label = bookmarks ? "收藏题目" : dayLabel(item.answered_at);
    groups.set(label, [...(groups.get(label) ?? []), item]);
  }
  const filtered = !!(keyword || verdict || dateFrom || dateTo);
  return (
    <div className={`page history history-v2${bookmarks ? " history-v2--bookmarks" : ""}`}>
      <PageHeader title={title} />
      {sessionId && (
        <div className="history-scope">
          <UIIcon name="file" width="18" height="18" />
          <span>仅显示本次小结的答题记录</span>
        </div>
      )}
      {kpId && (
        <div className="history-scope">
          <UIIcon name="book" width="18" height="18" />
          <span>仅显示当前知识点的答题记录</span>
        </div>
      )}
      <div className="history-controls">
        <div className="history-search">
          <svg
            width="19"
            height="19"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.8"
            aria-hidden="true"
          >
            <circle cx="10.5" cy="10.5" r="6.5" />
            <path d="m16 16 5 5" />
          </svg>
          <input
            type="search"
            aria-label="搜索题目"
            placeholder={bookmarks ? "搜索收藏题目" : "搜索题目"}
            value={input}
            onChange={(event) => setInput(event.target.value)}
          />
          {input && (
            <PressButton
              aria-label="清除搜索"
              className="history-icon-button"
              onClick={() => {
                setInput("");
                updateParams({ keyword: "" });
              }}
            >
              <UIIcon name="close" width="18" height="18" />
            </PressButton>
          )}
        </div>
        <div className="history-filter-tabs" aria-label="答题结果筛选">
          {filters.map(([value, label]) => (
            <PressButton
              key={value}
              aria-pressed={verdict === value}
              onClick={() => updateParams({ verdict: value })}
            >
              {label}
            </PressButton>
          ))}
        </div>
        <div className="history-toolbar">
          <span aria-live="polite">
            {current
              ? `${filtered ? "找到" : "共"} ${current.total} ${bookmarks ? "道收藏" : "条记录"}`
              : "正在加载…"}
          </span>
          {!sessionId && (
            <DateFilter
              value={dateFrom && dateTo ? { date_from: dateFrom, date_to: dateTo } : null}
              onChange={(range) =>
                updateParams({ date_from: range?.date_from ?? "", date_to: range?.date_to ?? "" })
              }
            />
          )}
        </div>
      </div>
      <div className="history-body" aria-busy={loading}>
        {items.length > 0 && <AIGeneratedNotice />}
        {initialLoading ? (
          <StateView title="正在加载题目" />
        ) : error && !items.length ? (
          <StateView
            error
            title="题目加载失败"
            message="请检查网络后重试"
            action={
              <PressButton
                className="ui-text-button"
                onClick={() => setRetry((value) => value + 1)}
              >
                重新加载
              </PressButton>
            }
          />
        ) : !items.length ? (
          <StateView
            title={filtered ? "没有找到相关题目" : emptyText}
            message={
              filtered
                ? "试试其他关键词，或调整筛选条件"
                : bookmarks
                  ? "答题时收藏的题目会显示在这里"
                  : "完成答题后，可在这里回顾题目与解析"
            }
            action={
              filtered && (
                <PressButton
                  className="ui-text-button"
                  onClick={() => {
                    setInput("");
                    updateParams({ keyword: "", verdict: "", date_from: "", date_to: "" });
                  }}
                >
                  清除筛选
                </PressButton>
              )
            }
          />
        ) : (
          <>
            {[...groups].map(([label, entries]) => (
              <section className="history-group" key={label}>
                {!bookmarks && <h2 className="history-group-label">{label}</h2>}
                <div className="history-records">
                  {entries.map((item) => (
                    <article className="history-record" key={item.response_id}>
                      <PressButton
                        className="history-record-main"
                        onClick={() =>
                          navigate(`/history/${item.response_id}`, {
                            state: { from: bookmarks ? "bookmarks" : "history" },
                          })
                        }
                      >
                        <span className="history-record-top">
                          <span className={`history-result history-result--${item.final_verdict}`}>
                            {verdictLabels[item.final_verdict] ?? "待定"}
                          </span>
                          <span>
                            {typeLabels[item.question_type] ?? item.question_type}
                            {item.question_content.dialogue ? " · 对话题" : ""}
                          </span>
                        </span>
                        <span className="history-record-question">
                          {markdownToPlainText(item.question_content.stem)}
                        </span>
                        <span className="history-record-source">
                          {item.kp_title}
                          <span> · {item.outline_domain}</span>
                        </span>
                        <span className="history-record-time">
                          {new Date(item.answered_at).toLocaleString(
                            "zh-CN",
                            bookmarks
                              ? {
                                  month: "numeric",
                                  day: "numeric",
                                  hour: "2-digit",
                                  minute: "2-digit",
                                }
                              : { hour: "2-digit", minute: "2-digit", hour12: false },
                          )}
                          <UIIcon name="next" width="16" height="16" />
                        </span>
                      </PressButton>
                      <PressButton
                        className={`history-record-bookmark${item.is_bookmarked ? " is-saved" : ""}`}
                        aria-label={item.is_bookmarked ? "取消收藏" : "收藏题目"}
                        aria-pressed={item.is_bookmarked}
                        disabled={pending.has(item.question_id)}
                        onClick={() => void handleBookmark(item)}
                      >
                        <StarIcon filled={item.is_bookmarked} size={20} />
                      </PressButton>
                    </article>
                  ))}
                </div>
              </section>
            ))}
            {error ? (
              <div className="history-tail" role="alert">
                更多题目加载失败
                <PressButton
                  className="ui-text-button"
                  onClick={() => setRetry((value) => value + 1)}
                >
                  重试
                </PressButton>
              </div>
            ) : (
              <div className="history-tail" ref={sentinel}>
                {loading ? "正在加载…" : hasMore ? "" : "已显示全部题目"}
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}
