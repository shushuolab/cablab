import GuideHint from "@/components/onboarding/GuideHint";
import { completeGuide } from "@/stores/onboarding";
import { useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { createPortal } from "react-dom";
import { useNavigate, useParams } from "react-router-dom";
import PressButton from "@/components/ui/PressButton";
import "@/styles/material-flow.css";

import PageHeader from "@/components/PageHeader";
import { getLearningSummaries } from "@/services/outline";
import type { LearningSummaryItem, OutlineLearningSummary } from "@/services/outline";
import { onBackPress } from "@/utils/backIntercept";
import "@/styles/learning-summary.css";
import AIGeneratedNotice from "@/components/common/AIGeneratedNotice";

const PAGE_SIZE = 20;
const LABELS: Record<string, string> = {
  掌握趋势: "掌握情况",
  薄弱点与误区: "薄弱点",
  已覆盖内容: "学过的内容",
  未解决疑惑: "待解疑惑",
};
const FILTERS = [
  ["all", "全部"],
  ["ready", "已有小结"],
  ["empty", "暂无小结"],
] as const;

type IconName = "help" | "search" | "close" | "chevron" | "check" | "book" | "filter";
function Icon({ name }: { name: IconName }) {
  const paths: Record<IconName, ReactNode> = {
    help: (
      <>
        <circle cx="12" cy="12" r="9" />
        <path d="M9.5 9a2.5 2.5 0 0 1 5 .5c0 1.5-2.5 2-2.5 3.5M12 16.5h.01" />
      </>
    ),
    search: (
      <>
        <circle cx="10.5" cy="10.5" r="6.5" />
        <path d="m16 16 4 4" />
      </>
    ),
    close: <path d="m6 6 12 12M6 18 18 6" />,
    chevron: <path d="m8 10 4 4 4-4" />,
    check: <path d="m5 12 4 4L19 6" />,
    book: (
      <>
        <path d="M12 5C9 3 5 3 3 4v15c3-1 6-1 9 1 3-2 6-2 9-1V4c-2-1-6-1-9 1Zm0 0v15" />
        <path d="M6 8h3M6 12h3m6-4h3m-3 4h3" />
      </>
    ),
    filter: (
      <>
        <path d="M4 7h16M7 12h10m-7 5h4" />
      </>
    ),
  };
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {paths[name]}
    </svg>
  );
}

function SummaryContent({ text }: { text: string }) {
  return text
    .split(/\n+/)
    .filter(Boolean)
    .map((line, index) => {
      const match = line
        .trim()
        .match(/^(掌握趋势|薄弱点与误区|已覆盖内容|未解决疑惑)\s*[:：]\s*(.*)$/);
      return match ? (
        <section className="ls-section" key={index}>
          <h3>{LABELS[match[1] ?? ""]}</h3>
          <p>{match[2] || "暂无相关记录"}</p>
        </section>
      ) : (
        <p className="ls-text" key={index}>
          {line}
        </p>
      );
    });
}

function preview(text: string) {
  return text
    .replace(/(?:^|\n)\s*(?:掌握趋势|薄弱点与误区|已覆盖内容|未解决疑惑)\s*[:：]\s*/g, " ")
    .trim();
}

function formatTime(value: string) {
  return new Date(value).toLocaleString("zh-CN", {
    year: "numeric",
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

/** 局部弹层：锁定滚动、拦截系统返回、管理键盘焦点，关闭后回到入口。 */
function SummarySheet({
  title,
  description,
  onClose,
  children,
}: {
  title: string;
  description?: string;
  onClose: () => void;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const previousFocus = document.activeElement;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    ref.current?.focus({ preventScroll: true });
    const unregister = onBackPress(() => {
      onClose();
      return true;
    });
    return () => {
      document.body.style.overflow = previousOverflow;
      unregister();
      if (previousFocus instanceof HTMLElement) previousFocus.focus({ preventScroll: true });
    };
  }, [onClose]);
  return createPortal(
    <div className="ls-sheet-overlay" onClick={onClose}>
      <div
        ref={ref}
        tabIndex={-1}
        className="ls-sheet"
        role="dialog"
        aria-modal="true"
        aria-labelledby="ls-sheet-title"
        onClick={(event) => event.stopPropagation()}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            event.stopPropagation();
            onClose();
          }
          if (event.key !== "Tab") return;
          const nodes = ref.current?.querySelectorAll<HTMLElement>('button, input, [tabindex="0"]');
          const first = nodes?.[0];
          const last = nodes?.[nodes.length - 1];
          if (
            event.shiftKey &&
            (document.activeElement === first || document.activeElement === ref.current)
          ) {
            event.preventDefault();
            last?.focus();
          } else if (!event.shiftKey && document.activeElement === last) {
            event.preventDefault();
            first?.focus();
          }
        }}
      >
        <div className="ls-sheet-handle" />
        <header className="ls-sheet-header">
          <div>
            <h2 id="ls-sheet-title">{title}</h2>
            {description && <p>{description}</p>}
          </div>
          <button className="ls-icon-button ls-sheet-close" aria-label="关闭" onClick={onClose}>
            <Icon name="close" />
          </button>
        </header>
        <div className="ls-sheet-body">{children}</div>
      </div>
    </div>,
    document.body,
  );
}

function SummaryCard({
  item,
  initiallyOpen,
}: {
  item: LearningSummaryItem;
  initiallyOpen: boolean;
}) {
  const [open, setOpen] = useState(initiallyOpen);
  const ref = useRef<HTMLDetailsElement>(null);
  const emptyText =
    item.status === "processing"
      ? "学习记录正在整理，稍后可查看小结。"
      : item.status === "failed"
        ? "本次整理尚未完成，后续有新学习记录时会再次尝试。"
        : "参与答题、对话或听完一课后，小结会逐步形成。";
  return (
    <details
      ref={ref}
      className={`ls-card ${item.summary ? "" : "ls-card-empty"}`}
      open={open}
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary>
        <span className="ls-card-meta">
          <span className="ls-chapter">
            {item.chapter_title || `第 ${item.chapter_index + 1} 章`}
          </span>
          {(item.updating || !item.summary) && (
            <span className={`ls-status ${item.updating ? "is-processing" : ""}`}>
              {item.updating || item.status === "processing"
                ? "整理中"
                : item.status === "failed"
                  ? "待整理"
                  : "暂无小结"}
            </span>
          )}
        </span>
        <div className="ls-card-title">
          <h2>{item.title}</h2>
          <span className="ls-chevron">
            <Icon name="chevron" />
          </span>
        </div>
        {item.summary && <p className="ls-preview">{preview(item.summary)}</p>}
      </summary>
      <div className="ls-card-body">
        {item.summary ? (
          <SummaryContent text={item.summary} />
        ) : (
          <p className="ls-text ls-empty-description">{emptyText}</p>
        )}
        <div className="ls-card-footer">
          {item.record_updated_at && (
            <span className="ls-time">
              记录更新于{" "}
              <time dateTime={item.record_updated_at}>{formatTime(item.record_updated_at)}</time>
            </span>
          )}
          {item.summary && (
            <button
              className="ls-collapse"
              onClick={() => {
                const top = ref.current?.getBoundingClientRect().top ?? 0;
                setOpen(false);
                if (top < 0) ref.current?.scrollIntoView({ block: "start", behavior: "instant" });
              }}
            >
              收起
              <Icon name="chevron" />
            </button>
          )}
        </div>
      </div>
    </details>
  );
}

export default function OutlineDetail() {
  const { id } = useParams<{ id: string }>();
  // 目标切换时重建页面状态，避免旧目标内容及筛选短暂混入新页面。
  return <LearningSummaryPage key={id} id={id} />;
}

function LearningSummaryPage({ id }: { id: string | undefined }) {
  const navigate = useNavigate();
  const [data, setData] = useState<OutlineLearningSummary | null>(null);
  const [error, setError] = useState(false);
  const [loading, setLoading] = useState(true);
  const [attempt, setAttempt] = useState(0);
  const [sheet, setSheet] = useState<"help" | "chapters" | null>(null);
  const closeSheet = useCallback(() => setSheet(null), []);
  const [query, setQuery] = useState("");
  const [chapterQuery, setChapterQuery] = useState("");
  const [filter, setFilter] = useState("all");
  const [chapter, setChapter] = useState("all");
  const [limit, setLimit] = useState(PAGE_SIZE);
  const moreRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let cancelled = false;
    if (!id) return;
    getLearningSummaries(id)
      .then((result) => {
        if (!cancelled) {
          setData(result);
          setLoading(false);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setError(true);
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [id, attempt]);

  const items = data?.items ?? [];
  const available = items.filter((item) => item.summary).length;
  const chapters = [
    ...new Map(
      items.map((item) => [
        item.chapter_index,
        item.chapter_title || `第 ${item.chapter_index + 1} 章`,
      ]),
    ).entries(),
  ];
  const scoped = items.filter(
    (item) =>
      item.title.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()) &&
      (chapter === "all" || String(item.chapter_index) === chapter),
  );
  const filtered = scoped.filter(
    (item) => filter === "all" || (filter === "ready" ? !!item.summary : !item.summary),
  );
  const countFor = (key: string) =>
    scoped.filter((item) => key === "all" || (key === "ready" ? !!item.summary : !item.summary))
      .length;
  const chapterLabel =
    chapter === "all" ? "全部章节" : chapters.find(([index]) => String(index) === chapter)?.[1];

  useEffect(() => {
    const sentinel = moreRef.current;
    if (!sentinel || !window.IntersectionObserver) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) setLimit((value) => value + PAGE_SIZE);
      },
      { rootMargin: "240px 0px" },
    );
    observer.observe(sentinel);
    return () => observer.disconnect();
  }, [limit, filtered.length, loading]);

  useEffect(() => {
    completeGuide("summary-entry");
  }, []);

  const resetFilters = () => {
    setQuery("");
    setFilter("all");
    setChapter("all");
    setLimit(PAGE_SIZE);
  };
  return (
    <div className="page learning-summary">
      <PageHeader
        title={data?.domain || "知识点"}
        extra={
          <button
            className="ls-icon-button ls-help-button"
            aria-label="学习小结说明"
            aria-haspopup="dialog"
            onClick={() => setSheet("help")}
          >
            <Icon name="help" />
          </button>
        }
      />
      <nav className="mf-goal-tabs" aria-label="目标内容">
        <PressButton aria-current="page">知识点</PressButton>
        <PressButton
          onClick={() => {
            navigate(`/outlines/${id}/materials`);
          }}
        >
          资料
        </PressButton>
      </nav>
      <GuideHint id="summary" title="学习积累" enabled={!loading && !error && !sheet}>
        汇集答题、追问、对谈、已听完课堂和知识卡对话，逐步用于后续学习。
      </GuideHint>
      {loading ? (
        <div className="ls-skeleton" aria-label="正在加载学习小结" role="status">
          <div />
          <div />
          {[1, 2, 3].map((key) => (
            <div key={key} />
          ))}
        </div>
      ) : error || !data ? (
        <div className="ls-empty" role="alert">
          <span className="ls-empty-icon">
            <Icon name="book" />
          </span>
          <h2>暂时无法加载</h2>
          <p>请检查网络后重试</p>
          <button
            className="ls-text-button"
            onClick={() => {
              setError(false);
              setLoading(true);
              setAttempt((value) => value + 1);
            }}
          >
            重新加载
          </button>
        </div>
      ) : (
        <>
          <section className="ls-overview">
            <h2>{data.domain}</h2>
            {available > 0 && <AIGeneratedNotice />}
            <p>
              <span>{items.length} 个知识点</span>
              <span className="ls-overview-dot">·</span>
              <span>
                <strong>{available}</strong> 个已有小结
              </span>
            </p>
          </section>
          {available === 0 && items.length > 0 && (
            <div className="ls-notice">
              <span className="ls-notice-icon">
                <Icon name="book" />
              </span>
              <div>
                <strong>你的学习，会在这里留下记录</strong>
                <p>完成答题、对话或听课后，AI 会逐步整理学习情况。</p>
              </div>
            </div>
          )}
          {items.length > 0 && (
            <div className="ls-controls">
              {items.length > 6 && (
                <label className="ls-search">
                  <Icon name="search" />
                  <input
                    aria-label="搜索知识点"
                    placeholder="搜索知识点"
                    value={query}
                    onChange={(event) => {
                      setQuery(event.target.value);
                      setLimit(PAGE_SIZE);
                    }}
                  />
                  {query && (
                    <button
                      className="ls-search-clear"
                      aria-label="清除搜索"
                      onClick={() => {
                        setQuery("");
                        setLimit(PAGE_SIZE);
                      }}
                    >
                      <Icon name="close" />
                    </button>
                  )}
                </label>
              )}
              <div className="ls-filters" aria-label="小结筛选">
                {FILTERS.map(([key, label]) => (
                  <button
                    key={key}
                    aria-pressed={filter === key}
                    onClick={() => {
                      setFilter(key);
                      setLimit(PAGE_SIZE);
                    }}
                  >
                    {label}
                    <span>{countFor(key)}</span>
                  </button>
                ))}
              </div>
              {chapters.length > 1 && (
                <div className="ls-list-toolbar">
                  <span>
                    {query ? `找到 ${filtered.length} 个知识点` : `${filtered.length} 个知识点`}
                  </span>
                  <button
                    className={`ls-chapter-button ${chapter !== "all" ? "is-active" : ""}`}
                    aria-haspopup="dialog"
                    onClick={() => {
                      setChapterQuery("");
                      setSheet("chapters");
                    }}
                  >
                    <Icon name="filter" />
                    <span>{chapterLabel}</span>
                    <Icon name="chevron" />
                  </button>
                </div>
              )}
            </div>
          )}
          <div className="ls-list">
            {filtered.slice(0, limit).map((item) => (
              <SummaryCard key={item.kp_id} item={item} initiallyOpen={items.length === 1} />
            ))}
          </div>
          {filtered.length === 0 && (
            <div className="ls-empty">
              <span className="ls-empty-icon">
                <Icon name={items.length ? "search" : "book"} />
              </span>
              <h2>{items.length ? "没有找到相关知识点" : "暂无知识点"}</h2>
              <p>
                {items.length
                  ? "试试其他关键词，或调整筛选条件"
                  : "该目标的知识点准备好后会显示在这里"}
              </p>
              {items.length > 0 && (
                <button className="ls-text-button" onClick={resetFilters}>
                  清除筛选
                </button>
              )}
            </div>
          )}
          {filtered.length > limit ? (
            <div className="ls-list-tail" ref={moreRef}>
              <button onClick={() => setLimit((value) => value + PAGE_SIZE)}>
                继续查看
                <Icon name="chevron" />
              </button>
            </div>
          ) : (
            filtered.length > 6 && (
              <div className="ls-list-tail ls-list-end">
                <span />
                已显示全部 {filtered.length} 个知识点
                <span />
              </div>
            )
          )}
        </>
      )}
      {sheet === "help" && (
        <SummarySheet
          title="关于学习小结"
          description="记录学习，也让后续学习更适合你"
          onClose={closeSheet}
        >
          <div className="ls-help">
            <section>
              <h3>汇集你的学习记录</h3>
              <p>
                AI
                根据答题、问一问、对答如流、轻松一课和知识卡片对话，整理每个知识点的掌握情况、薄弱点和疑惑。
              </p>
            </section>
            <section>
              <h3>随学习自动更新</h3>
              <p>学习记录满足整理条件后会自动汇入，更新可能稍有延迟。这里展示最近保留的小结。</p>
            </section>
            <section>
              <h3>帮助安排后续学习</h3>
              <p>
                小结也会用于后续出题、讲解和对话，帮助 AI
                调整重点。内容可能存在遗漏，不等同于掌握度评分。
              </p>
            </section>
            <p className="ls-help-note">
              “记录更新时间”包含后台处理或重试时间，不等于小结生成时间。
            </p>
          </div>
        </SummarySheet>
      )}
      {sheet === "chapters" && (
        <SummarySheet
          title="选择章节"
          description={`${chapters.length} 个章节，可按章节查看知识点`}
          onClose={closeSheet}
        >
          {chapters.length > 8 && (
            <label className="ls-search ls-chapter-search">
              <Icon name="search" />
              <input
                aria-label="搜索章节"
                placeholder="搜索章节"
                value={chapterQuery}
                onChange={(event) => setChapterQuery(event.target.value)}
              />
            </label>
          )}
          <div className="ls-chapter-options" role="group" aria-label="章节">
            {[["all", "全部章节"], ...chapters.map(([index, title]) => [String(index), title])]
              .filter(([, title]) =>
                title?.toLocaleLowerCase().includes(chapterQuery.trim().toLocaleLowerCase()),
              )
              .map(([key, title]) => (
                <button
                  key={key}
                  aria-pressed={chapter === key}
                  onClick={() => {
                    setChapter(key ?? "all");
                    setLimit(PAGE_SIZE);
                    closeSheet();
                  }}
                >
                  <span className="ls-chapter-option-copy">
                    <span>{title}</span>
                    <small>
                      {key === "all"
                        ? items.length
                        : items.filter((item) => String(item.chapter_index) === key).length}{" "}
                      个知识点
                    </small>
                  </span>
                  <span className="ls-selection-mark">
                    {chapter === key && <Icon name="check" />}
                  </span>
                </button>
              ))}
          </div>
          {chapterQuery &&
            !chapters.some(([, title]) =>
              title.toLocaleLowerCase().includes(chapterQuery.trim().toLocaleLowerCase()),
            ) &&
            !"全部章节".includes(chapterQuery.trim()) && (
              <p className="ls-chapter-no-results">没有找到相关章节</p>
            )}
        </SummarySheet>
      )}
    </div>
  );
}
