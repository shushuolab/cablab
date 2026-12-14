import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import PageHeader from "@/components/PageHeader";
import AlertDialog from "@/components/AlertDialog";
import PressButton from "@/components/ui/PressButton";
import StateView from "@/components/ui/StateView";
import UIIcon from "@/components/ui/UIIcon";
import { usePressFeedback } from "@/hooks/usePressFeedback";
import { useAuthStore } from "@/stores/auth";
import {
  deleteDebate,
  listDebates,
  type DebateCategory,
  type DebateSession,
} from "@/services/debate";
import { formatPastDateTime } from "@/utils/timeFormat";

const LIMIT = 20;

function statusLabel(session: DebateSession) {
  if (session.status === "finished") {
    if (session.finish_reason === "draw") return "本场平局";
    if (!session.recap) return "复盘整理中";
    return session.winner === session.user_side ? "本场获胜" : "本场结束";
  }
  if (session.error) return "处理已中断 · 可重试";
  if (session.status === "preparing") return "辩题准备中";
  if (session.status === "ready") return session.phase === "editing" ? "待完善场景" : "等待选边";
  return "交锋中";
}

function DebateRecord({ session, onDelete }: { session: DebateSession; onDelete?: () => void }) {
  const navigate = useNavigate();
  const press = usePressFeedback();
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const origin = useRef<{ x: number; y: number } | null>(null);
  const suppressClick = useRef(false);
  const clear = useCallback(() => {
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = null;
    origin.current = null;
  }, []);
  useEffect(() => {
    const cancel = () => {
      if (origin.current) suppressClick.current = true;
      clear();
    };
    window.addEventListener("scroll", cancel, true);
    window.addEventListener("blur", cancel);
    return () => {
      clear();
      window.removeEventListener("scroll", cancel, true);
      window.removeEventListener("blur", cancel);
    };
  }, [clear]);
  const title = session.topic?.title || session.custom_title || session.goal_name;
  return (
    <article className="debate-record">
      <button
        {...press.props}
        type="button"
        className="debate-record-main"
        aria-label={`${title}，${statusLabel(session)}`}
        onPointerDown={(event) => {
          press.props.onPointerDown(event);
          clear();
          suppressClick.current = false;
          if (!onDelete || event.button !== 0) return;
          origin.current = { x: event.clientX, y: event.clientY };
          timer.current = setTimeout(() => {
            suppressClick.current = true;
            clear();
            press.props.onPointerCancel();
            onDelete();
          }, 500);
        }}
        onPointerMove={(event) => {
          press.props.onPointerMove(event);
          const start = origin.current;
          if (start && Math.hypot(event.clientX - start.x, event.clientY - start.y) > 8) {
            suppressClick.current = true;
            clear();
          }
        }}
        onPointerUp={() => {
          clear();
          press.props.onPointerUp();
        }}
        onPointerCancel={() => {
          clear();
          press.props.onPointerCancel();
        }}
        onPointerLeave={() => {
          clear();
          press.props.onPointerLeave();
        }}
        onLostPointerCapture={() => {
          clear();
          press.props.onLostPointerCapture();
        }}
        onBlur={() => {
          clear();
          press.props.onBlur();
        }}
        onContextMenu={(event) => event.preventDefault()}
        onKeyDown={(event) => {
          press.props.onKeyDown();
          suppressClick.current = false;
          if (onDelete && (event.key === "Delete" || event.key === "ContextMenu")) {
            event.preventDefault();
            onDelete();
          }
        }}
        onClick={(event) => {
          if (suppressClick.current || press.shouldCancel(event)) {
            event.preventDefault();
            return;
          }
          navigate(`/scenes/debate/${session.id}`, { state: { fromDebateLibrary: true } });
        }}
      >
        <span
          className={`debate-record-status${session.status === "finished" ? " is-finished" : ""}`}
        >
          {statusLabel(session)}
        </span>
        <strong>{title}</strong>
        <span className="debate-record-goal">{session.goal_name}</span>
        <time dateTime={session.created_at}>{formatPastDateTime(session.created_at)}</time>
        <UIIcon name="next" width="18" height="18" />
      </button>
    </article>
  );
}

export default function DebateLibrary() {
  const scope = useAuthStore((state) => state.user?.id ?? "anonymous");
  const [params, setParams] = useSearchParams();
  const category = params.get("tab") === "finished" ? "finished" : "ongoing";
  return (
    <div className="debate-page debate-library">
      <PageHeader title="我的辩论" />
      <div className="debate-library-tabs" role="tablist" aria-label="辩论记录分类">
        {(
          [
            ["ongoing", "进行中"],
            ["finished", "已完成"],
          ] as const
        ).map(([value, label]) => (
          <PressButton
            key={value}
            role="tab"
            id={`debate-tab-${value}`}
            aria-controls="debate-library-panel"
            aria-selected={category === value}
            onClick={() => {
              if (value !== category)
                setParams(value === "finished" ? { tab: value } : {}, { replace: true });
            }}
          >
            {label}
          </PressButton>
        ))}
      </div>
      <div id="debate-library-panel" role="tabpanel" aria-labelledby={`debate-tab-${category}`}>
        <DebateRecords key={`${scope}:${category}`} category={category} />
      </div>
    </div>
  );
}

function DebateRecords({ category }: { category: DebateCategory }) {
  const [items, setItems] = useState<DebateSession[]>([]);
  const [hasMore, setHasMore] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState<DebateSession | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState("");
  const deleteLock = useRef(false);
  const busy = useRef(false);
  const sequence = useRef(0);
  const mounted = useRef(false);
  const load = useCallback(
    async (offset = 0, limit = LIMIT) => {
      if (busy.current && offset > 0) return;
      const request = ++sequence.current;
      busy.current = true;
      setLoading(true);
      setError("");
      try {
        const result = await listDebates(category, offset, limit);
        if (!mounted.current || request !== sequence.current) return;
        setItems((previous) =>
          offset
            ? [...new Map([...previous, ...result.sessions].map((s) => [s.id, s])).values()]
            : result.sessions,
        );
        setHasMore(result.has_more);
      } catch {
        if (mounted.current && request === sequence.current) setError("辩论记录加载失败，请重试");
      } finally {
        if (request === sequence.current) {
          busy.current = false;
          if (mounted.current) setLoading(false);
        }
      }
    },
    [category],
  );
  useEffect(() => {
    mounted.current = true;
    const timer = setTimeout(() => void load(), 0);
    return () => {
      mounted.current = false;
      clearTimeout(timer);
    };
  }, [load]);
  async function remove() {
    if (!selected || deleteLock.current) return;
    deleteLock.current = true;
    setDeleting(true);
    setDeleteError("");
    try {
      await deleteDebate(selected.id);
      if (!mounted.current) return;
      setItems((previous) => previous.filter((s) => s.id !== selected.id));
      setSelected(null);
      // 删除后重新从第一页加载，避免 offset 位移漏掉下一条记录。
      await load();
    } catch {
      if (mounted.current) setDeleteError("删除失败，请稍后重试");
    } finally {
      deleteLock.current = false;
      if (mounted.current) setDeleting(false);
    }
  }
  return (
    <>
      <p className="debate-library-hint">
        {category === "ongoing" ? "随时继续，长按记录可删除" : "回顾交锋过程与本场复盘"}
      </p>
      {!items.length ? (
        <StateView
          title={
            loading
              ? "正在加载辩论"
              : error || (category === "ongoing" ? "暂无进行中的辩论" : "暂无已完成的辩论")
          }
          error={!!error}
          message={
            !loading && !error
              ? category === "ongoing"
                ? "开始一场辩论后，可以在这里继续"
                : "完成辩论后，可在这里查看复盘"
              : undefined
          }
          action={
            error ? (
              <PressButton className="debate-secondary" onClick={() => void load()}>
                重新加载
              </PressButton>
            ) : undefined
          }
        />
      ) : (
        <div className="debate-library-records">
          {items.map((session) => (
            <DebateRecord
              key={session.id}
              session={session}
              onDelete={
                category === "ongoing"
                  ? () => {
                      setDeleteError("");
                      setSelected(session);
                    }
                  : undefined
              }
            />
          ))}
        </div>
      )}
      {items.length > 0 && (hasMore || error) && (
        <div className="debate-library-more">
          {error && <p role="alert">{error}</p>}
          <PressButton
            className="debate-secondary"
            disabled={loading}
            onClick={() => void load(items.length)}
          >
            {loading ? "正在加载…" : error ? "重新加载" : "加载更多"}
          </PressButton>
        </div>
      )}
      <AlertDialog
        open={!!selected}
        title="删除这场辩论？"
        confirmText={deleting ? "正在删除…" : "删除"}
        description={
          <>
            <p>{selected?.topic?.title || selected?.custom_title || selected?.goal_name}</p>
            <p>辩论及发言记录将被删除，无法恢复。</p>
            {deleteError && <p role="alert">{deleteError}</p>}
          </>
        }
        onCancel={() => setSelected(null)}
        onConfirm={() => void remove()}
        pending={deleting}
      />
    </>
  );
}
