import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { useLocation, useNavigate, useParams } from "react-router-dom";
import AlertDialog from "@/components/AlertDialog";
import ChatInput from "@/components/common/ChatInput";
import AIGeneratedNotice from "@/components/common/AIGeneratedNotice";
import DebateStage, { DebateMascot, VictoryScale } from "@/components/debate/DebateStage";
import DebatePreparingScene from "@/components/debate/DebatePreparingScene";
import CustomDebateSetup from "@/components/debate/CustomDebateSetup";
import CustomDebateRejected from "@/components/debate/CustomDebateRejected";
import DebateRounds from "@/components/debate/DebateRounds";
import useScorePlayback from "@/components/debate/useScorePlayback";
import DebateTopicForm, {
  DebateModeSwitch,
  type TopicMode,
} from "@/components/debate/DebateTopicForm";
import BottomSheet from "@/components/ui/BottomSheet";
import PressButton from "@/components/ui/PressButton";
import UIIcon from "@/components/ui/UIIcon";
import { listOutlines } from "@/services/outline";
import { AppError } from "@/services/api";
import {
  assistDebate,
  concedeDebate,
  confirmDebateSetup,
  createDebate,
  getDebate,
  getDebateMessages,
  OPPONENT_LEVELS,
  retryDebate,
  sendDebateMessage,
  sideLabel,
  startDebate,
  type DebateMessage,
  type DebateSession,
  type DebateSide,
  type OpponentLevel,
  type DebateRoundCount,
} from "@/services/debate";
import { useAuthStore } from "@/stores/auth";
import { useMascotStore } from "@/stores/mascot";
import { useToastStore } from "@/stores/toast";
import type { OutlineSummary } from "@/types/outline";
import { createUuid } from "@/utils/uuid";

const phaseLabels: Record<string, string> = {
  designing: "正在设计辩题",
  researching: "正在查阅资料",
  polishing: "正在审查辩题",
  judging: "裁判正在评估",
  verifying: "正在核验事实",
  opponent: "对方正在思考",
  assisting: "AI 正在帮你组织发言",
  recap: "正在整理本场复盘",
  awaiting_user: "轮到你回应",
};
const errorText = (error: unknown) =>
  error instanceof Error ? error.message : "暂时未能完成，请重试";

function Header({
  onBack,
  onHelp,
  extra,
  children,
}: {
  onBack: () => void;
  onHelp?: () => void;
  extra?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <header className="debate-header">
      <PressButton className="ui-icon-button" aria-label="返回场景" onClick={onBack}>
        <UIIcon name="back" />
      </PressButton>
      <h1>{children ?? "针锋相对"}</h1>
      {extra ?? (
        <PressButton className="ui-icon-button debate-help" aria-label="辩论规则" onClick={onHelp}>
          ?
        </PressButton>
      )}
    </header>
  );
}

function Rules({ onClose, fixed = true }: { onClose: () => void; fixed?: boolean }) {
  return (
    <BottomSheet title="辩论规则" onClose={onClose}>
      <div className="debate-rules">
        <h3>用论证推动天平</h3>
        <p>
          正方先发言，双方轮流回应。事实准确、理由成立、有效回应对手，都有助于赢得优势；重复观点不会重复得分。
        </p>
        <h3>{fixed ? "固定轮次，按得分判胜" : "赛点与最后回应"}</h3>
        <p>
          {fixed
            ? "每轮双方各发言一次，轮次用尽后得分高者胜，得分相同则为平局。正分球落入发言方托盘，负分球落入对方托盘，零分不落球。"
            : "历史辩论沿用原赛点规则。一方取得明显优势后，对方还有一次回应机会；未能扳回则结束本场。"}
        </p>
        <h3>每场两次 AI 帮忙</h3>
        <p>AI 会直接为你发言一次。代打同样接受裁判评分，复盘会区分你的独立发言和 AI 帮助。</p>
        <h3>随时回来继续</h3>
        <p>
          离开不会判负，准备和处理中也可稍后返回。胜负代表本场论证表现，不代表某个立场在所有情况下都正确。
        </p>
      </div>
    </BottomSheet>
  );
}

export default function Debate() {
  const { debateId } = useParams();
  const userId = useAuthStore((s) => s.user?.id ?? "anonymous");
  return debateId ? (
    <DebateRoom key={`${userId}:${debateId}`} id={debateId} />
  ) : (
    <DebateEntry key={userId} />
  );
}

function DebateEntry() {
  const navigate = useNavigate();
  const mascot = useMascotStore((s) => s.selected);
  const location = useLocation();
  const entry = location.state as {
    mode?: TopicMode;
    customTitle?: string;
    outlineId?: string;
    roundLimit?: DebateRoundCount;
  } | null;
  const [mode, setMode] = useState<TopicMode>(entry?.mode === "custom" ? "custom" : "ai");
  const [customTitle, setCustomTitle] = useState(entry?.customTitle ?? "");
  const [roundLimit, setRoundLimit] = useState<DebateRoundCount>(entry?.roundLimit ?? 5);
  const [chooseGoal, setChooseGoal] = useState(false);
  const [targets, setTargets] = useState<OutlineSummary[]>([]);
  const [target, setTarget] = useState(entry?.outlineId ?? "");
  const [loading, setLoading] = useState(true);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const request = useRef(createUuid());
  const busy = useRef(false);
  const load = useCallback(async () => {
    try {
      const goals = await listOutlines();
      setError("");
      const available = goals.filter((g) => g.status !== "archived" && g.kp_stats.total > 0);
      setTargets(available);
      setTarget((current) =>
        available.some((goal) => goal.id === current) ? current : available[0]?.id || "",
      );
    } catch (err) {
      setError(errorText(err));
    } finally {
      setLoading(false);
    }
  }, []);
  useEffect(() => {
    const timer = setTimeout(() => void load(), 0);
    return () => clearTimeout(timer);
  }, [load]);
  async function begin() {
    if (!target || busy.current || (mode === "custom" && !customTitle.trim())) return;
    busy.current = true;
    setPending(true);
    setError("");
    try {
      const result = await createDebate(
        target,
        mascot,
        request.current,
        mode === "custom" ? customTitle.trim() : undefined,
        roundLimit,
      );
      navigate(`/scenes/debate/${result.id}`);
    } catch (err) {
      if (err instanceof AppError && err.status === 429) {
        useToastStore.getState().showToast(err.detail);
      } else setError(errorText(err));
    } finally {
      busy.current = false;
      setPending(false);
    }
  }
  return (
    <div className="debate-page debate-entry">
      <Header
        onBack={() => navigate("/scenes")}
        extra={
          <PressButton
            className="ui-text-button debate-library-entry"
            disabled={pending}
            onClick={() => {
              navigate("/scenes/debate", {
                replace: true,
                state: { mode, customTitle, outlineId: target, roundLimit },
              });
              navigate("/scenes/debate/library");
            }}
          >
            我的辩论
          </PressButton>
        }
      />
      <DebateModeSwitch
        mode={mode}
        disabled={pending}
        onChange={(value) => {
          setMode(value);
          setError("");
          request.current = createUuid();
        }}
      />
      {mode === "ai" && (
        <div className="debate-entry-hero">
          <span className="debate-entry-art">
            <DebateMascot variant={mascot} />
            <VictoryScale />
            <DebateMascot variant={mascot === "fold" ? "glyph" : "fold"} facing="left" />
          </span>
          <h2>围绕知识，展开交锋</h2>
          <p>选好学习目标，由 AI 生成辩题。</p>
        </div>
      )}
      {error && (
        <div className="debate-error" role="alert">
          <p>{error}</p>
          {loading ? null : <PressButton onClick={() => void load()}>重新加载</PressButton>}
        </div>
      )}
      {loading ? (
        <p className="debate-empty" role="status">
          正在加载学习目标…
        </p>
      ) : targets.length ? (
        <>
          {mode === "custom" ? (
            <PressButton
              className="debate-goal-selector"
              disabled={pending}
              onClick={() => setChooseGoal(true)}
            >
              <UIIcon name="book" />
              <strong>学习目标</strong>
              <span>{targets.find((goal) => goal.id === target)?.domain}</span>
              <UIIcon name="next" width="16" height="16" />
            </PressButton>
          ) : (
            <>
              <h2 className="debate-section-title">学习目标</h2>
              <div className="debate-targets">
                {targets.map((goal) => (
                  <PressButton
                    key={goal.id}
                    className="debate-target"
                    aria-pressed={target === goal.id}
                    disabled={pending}
                    onClick={() => {
                      setTarget(goal.id);
                      request.current = createUuid();
                    }}
                  >
                    <UIIcon name="book" />
                    <span>
                      <strong>{goal.domain}</strong>
                      <small>{goal.kp_stats.total} 个知识点</small>
                    </span>
                    <span className="debate-radio">{target === goal.id && <i />}</span>
                  </PressButton>
                ))}
              </div>
            </>
          )}
          <DebateRounds
            value={roundLimit}
            disabled={pending}
            onChange={(value) => {
              setRoundLimit(value);
              request.current = createUuid();
            }}
          />
          {mode === "custom" ? (
            <DebateTopicForm
              value={customTitle}
              onChange={(value) => {
                setCustomTitle(value);
                request.current = createUuid();
              }}
              onSubmit={() => void begin()}
              pending={pending}
              submitLabel={`校验并完善`}
            />
          ) : (
            <PressButton
              className="debate-primary"
              disabled={!target || pending}
              onClick={() => void begin()}
            >
              {pending ? "正在开始准备…" : `生成辩题`}
            </PressButton>
          )}
        </>
      ) : !error ? (
        <div className="debate-empty">
          <p>先添加一个学习目标，再开始辩论。</p>
          <PressButton className="debate-primary" onClick={() => navigate("/outlines/new/guided")}>
            添加学习目标
          </PressButton>
        </div>
      ) : null}
      {chooseGoal && (
        <BottomSheet title="选择学习目标" onClose={() => setChooseGoal(false)}>
          <div className="debate-targets">
            {targets.map((goal) => (
              <PressButton
                key={goal.id}
                className="debate-target"
                aria-pressed={target === goal.id}
                onClick={() => {
                  setTarget(goal.id);
                  request.current = createUuid();
                  setChooseGoal(false);
                }}
              >
                <UIIcon name="book" />
                <span>
                  <strong>{goal.domain}</strong>
                  <small>{goal.kp_stats.total} 个知识点</small>
                </span>
                <span className="debate-radio">{target === goal.id && <i />}</span>
              </PressButton>
            ))}
          </div>
        </BottomSheet>
      )}
    </div>
  );
}

function Message({ message, session }: { message: DebateMessage; session: DebateSession }) {
  const mine = message.side === session.user_side;
  return (
    <article className={`debate-message${mine ? " debate-message--mine" : ""}`}>
      <DebateMascot
        variant={mine ? session.user_mascot : session.opponent_mascot}
        facing={mine ? "right" : "left"}
      />
      <div>
        <strong>
          {mine ? "你" : "AI"} · {sideLabel(message.side)}
          {message.origin === "assist" && <small>AI 帮忙</small>}
        </strong>
        <p>{message.content}</p>
      </div>
    </article>
  );
}

function DebateRecords({ session, onClose }: { session: DebateSession; onClose: () => void }) {
  const [records, setRecords] = useState<DebateMessage[]>([]);
  const [more, setMore] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const lock = useRef(false);
  const load = useCallback(
    async (before?: number) => {
      if (lock.current) return;
      lock.current = true;
      try {
        const response = await getDebateMessages(session.id, before);
        setError("");
        setRecords((current) => (before ? [...response.messages, ...current] : response.messages));
        setMore(response.has_more);
      } catch (err) {
        setError(errorText(err));
      } finally {
        lock.current = false;
        setBusy(false);
      }
    },
    [session.id],
  );
  useEffect(() => {
    const timer = setTimeout(() => void load(), 0);
    return () => clearTimeout(timer);
  }, [load]);
  return (
    <BottomSheet title="交锋记录" onClose={onClose} presentation="page" className="debate-records">
      <AIGeneratedNotice />
      {more && (
        <PressButton
          className="debate-text-button"
          disabled={busy}
          onClick={() => void load(records[0]?.sequence)}
        >
          查看更早的发言
        </PressButton>
      )}
      {records.map((m) => (
        <div key={m.id}>
          <Message message={m} session={session} />
          {m.judgment && (
            <p className="debate-record-judgment">
              裁判：{m.judgment.reason}
              {m.judgment.verification && <span>核验：{m.judgment.verification.findings}</span>}
            </p>
          )}
        </div>
      ))}
      {busy && <p role="status">正在加载…</p>}
      {error && (
        <div className="debate-error" role="alert">
          <p>{error}</p>
          <PressButton onClick={() => void load(records[0]?.sequence)}>重试</PressButton>
        </div>
      )}
    </BottomSheet>
  );
}

function DebateRoom({ id }: { id: string }) {
  const location = useLocation();
  const navigate = useNavigate();
  const [session, setSession] = useState<DebateSession | null>(null);
  const playback = useScorePlayback(session);
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const [help, setHelp] = useState(false);
  const [records, setRecords] = useState(false);
  const [details, setDetails] = useState(false);
  const [concede, setConcede] = useState(false);
  const [side, setSide] = useState<DebateSide>("pro");
  const [opponentLevel, setOpponentLevel] = useState<OpponentLevel | null>(null);
  const [draft, setDraft] = useState("");
  const busy = useRef(false);
  const epoch = useRef(0);
  const sendRequest = useRef<{ content: string; id: string } | null>(null);
  const assistRequest = useRef<string | null>(null);
  const lastMessage = session?.messages.at(-1);
  const bottom = useRef<HTMLDivElement>(null);
  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      const version = epoch.current;
      try {
        if (!busy.current) {
          const result = await getDebate(id);
          if (alive && version === epoch.current) {
            setSession(result);
            setError("");
          }
        }
      } catch (err) {
        if (alive && version === epoch.current) setError(errorText(err));
      } finally {
        if (alive) timer = setTimeout(() => void poll(), 2000);
      }
    }
    void poll();
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [id]);
  useEffect(() => {
    bottom.current?.scrollIntoView({ block: "nearest" });
  }, [lastMessage?.id]);
  async function act(operation: () => Promise<DebateSession>): Promise<boolean> {
    if (busy.current) return false;
    busy.current = true;
    epoch.current++;
    setPending(true);
    setError("");
    try {
      setSession(await operation());
      return true;
    } catch (err) {
      if (err instanceof AppError && err.status === 429) {
        useToastStore.getState().showToast(err.detail);
      } else setError(errorText(err));
      return false;
    } finally {
      busy.current = false;
      epoch.current++;
      setPending(false);
    }
  }
  async function send(content: string): Promise<void | false> {
    if (!sendRequest.current || sendRequest.current.content !== content)
      sendRequest.current = { content, id: createUuid() };
    const ok = await act(() => sendDebateMessage(id, content, sendRequest.current!.id));
    if (!ok) return false;
    sendRequest.current = null;
  }
  async function assist() {
    assistRequest.current ??= createUuid();
    if (await act(() => assistDebate(id, assistRequest.current!))) assistRequest.current = null;
  }
  const back = () => {
    if ((location.state as { fromDebateLibrary?: boolean } | null)?.fromDebateLibrary) {
      navigate(-1);
      return;
    }
    navigate("/scenes/debate", {
      state: session?.custom_title
        ? {
            mode: "custom",
            customTitle: session.custom_title,
            outlineId: session.outline_id ?? undefined,
            roundLimit: session.round_limit ?? 5,
          }
        : undefined,
    });
  };
  const retry = () => void act(() => retryDebate(id));
  const finished = session?.status === "finished" && !playback.busy;
  const activeRoom =
    session?.status === "active" || (session?.status === "finished" && playback.busy);
  const readyToTalk =
    session?.phase === "awaiting_user" && !session.error && !pending && !playback.busy;
  const judging = [...(session?.messages ?? [])].reverse().find((m) => m.judgment)?.judgment;
  return (
    <div className={`debate-page${activeRoom ? " debate-room" : ""}`}>
      <Header onBack={back} onHelp={() => setHelp(true)}>
        {finished ? "本场复盘" : session?.phase === "editing" ? "完善场景" : "针锋相对"}
      </Header>
      {session && !activeRoom && <AIGeneratedNotice />}
      {!session ? (
        <div className="debate-empty" role="status">
          {error || "正在加载辩论…"}
        </div>
      ) : (
        <>
          {!activeRoom &&
            session.phase !== "editing" &&
            !(session.custom_title && session.status === "unsupported") && (
              <span className="debate-goal">
                <UIIcon name="book" width="16" height="16" />
                学习目标 · {session.goal_name}
              </span>
            )}
          {(error || session.error) && (
            <div className="debate-error" role="alert">
              <p>{session.error || error}</p>
              {session.error && (
                <PressButton disabled={pending} onClick={retry}>
                  重试继续
                </PressButton>
              )}
            </div>
          )}
          {session.status === "preparing" && <Preparing session={session} onLeave={back} />}
          {session.status === "unsupported" &&
            (session.custom_title ? (
              <CustomDebateRejected key={session.id} session={session} />
            ) : (
              <div className="debate-empty">
                <h2>换个目标试试</h2>
                <p>{session.topic?.reason}</p>
                <PressButton className="debate-primary" onClick={back}>
                  选择其他目标
                </PressButton>
              </div>
            ))}
          {session.status === "ready" && session.phase === "editing" && (
            <CustomDebateSetup
              key={session.id}
              session={session}
              pending={pending}
              onConfirm={(context, boundaries) =>
                void act(() => confirmDebateSetup(id, context, boundaries))
              }
            />
          )}
          {session.status === "ready" && session.phase !== "editing" && (
            <>
              <DebateStage session={session} choosing />
              <PressButton className="debate-context-button" onClick={() => setDetails(true)}>
                查看完整情境与讨论范围 <UIIcon name="next" width="13" height="13" />
              </PressButton>
              <h2 className="debate-section-title">选择你的立场</h2>
              <div className="debate-sides" role="group" aria-label="选择立场">
                {(["pro", "con"] as const).map((value) => (
                  <PressButton
                    key={value}
                    aria-pressed={side === value}
                    disabled={pending}
                    className="debate-side"
                    onClick={() => setSide(value)}
                  >
                    <b>{sideLabel(value)}</b>
                    <span>
                      {value === "pro" ? session.topic?.pro_position : session.topic?.con_position}
                    </span>
                    <span className="debate-radio">{side === value && <i />}</span>
                  </PressButton>
                ))}
              </div>
              <div className="debate-level-control">
                <h2>对手水平</h2>
                <div className="debate-levels" role="group" aria-label="对手水平">
                  {OPPONENT_LEVELS.map((level) => (
                    <PressButton
                      key={level.value}
                      className="debate-level"
                      aria-pressed={
                        (opponentLevel ?? session.opponent_level ?? "standard") === level.value
                      }
                      disabled={pending}
                      onClick={() => setOpponentLevel(level.value)}
                    >
                      {level.label}
                    </PressButton>
                  ))}
                </div>
              </div>
              <p className="debate-meta">
                {session.round_limit ? `${session.round_limit} 轮交锋` : "持续交锋"} · 含 2
                次帮忙与复盘
              </p>
              <PressButton
                className="debate-primary"
                disabled={pending}
                onClick={() =>
                  void act(() =>
                    startDebate(id, side, opponentLevel ?? session.opponent_level ?? "standard"),
                  )
                }
              >
                {pending ? "正在开始…" : `以${sideLabel(side)}开始`}
              </PressButton>
              <PressButton className="debate-text-button" onClick={back}>
                换个辩题
              </PressButton>
            </>
          )}
          {activeRoom && (
            <>
              <div className="debate-topic-heading">
                <h2>{session.topic?.title}</h2>
                <p>
                  第{" "}
                  {session.round_limit
                    ? `${Math.min(session.round_limit, Math.floor(playback.events.length / 2) + 1)} / ${session.round_limit}`
                    : Math.max(1, Math.ceil((lastMessage?.sequence ?? 1) / 2))}{" "}
                  轮 ·{" "}
                  {playback.busy
                    ? "正在计分"
                    : session.phase === "awaiting_user"
                      ? "轮到你"
                      : session.match_point
                        ? "赛点"
                        : "交锋"}
                </p>
              </div>
              <DebateStage
                session={
                  session.status === "finished"
                    ? { ...session, status: "active", winner: null }
                    : session
                }
                scoreEvents={playback.events}
                activeScore={playback.active}
                onScorePhaseEnd={playback.completePhase}
                onJudge={() => setDetails(true)}
              />
              <div className="debate-messages" aria-label="最近发言">
                {session.messages.slice(-2).map((m) => (
                  <Message key={m.id} message={m} session={session} />
                ))}
                <div ref={bottom} />
              </div>
              <footer className="debate-composer">
                <div className="debate-turn-status" role="status">
                  {playback.busy
                    ? "裁判正在计分…"
                    : session.error
                      ? "处理已暂停，重试后继续"
                      : (phaseLabels[session.phase] ?? "正在准备…")}
                  {session.phase !== "awaiting_user" && !session.error && (
                    <span className="debate-wait-dots">···</span>
                  )}
                </div>
                {session.match_point && readyToTalk && (
                  <p className="debate-match-hint">
                    这是你的最后一次回应机会，试着回应对方的关键论点。
                  </p>
                )}
                <div className="debate-tools">
                  <PressButton
                    className="debate-assist"
                    disabled={!readyToTalk || session.assists_remaining === 0}
                    onClick={() => void assist()}
                  >
                    ✧ AI 帮忙 · 剩 {session.assists_remaining} 次
                  </PressButton>
                  <PressButton onClick={() => setRecords(true)}>查看记录</PressButton>
                  <PressButton disabled={pending || playback.busy} onClick={() => setConcede(true)}>
                    认输
                  </PressButton>
                </div>
                <ChatInput
                  disabled={!readyToTalk}
                  onSend={send}
                  value={draft}
                  onValueChange={setDraft}
                  placeholder="回应对方的观点…"
                />
              </footer>
            </>
          )}
          {finished && (
            <>
              <div className="debate-result-title">
                <h2>
                  {session.winner === session.user_side ? "你赢得了本场辩论" : "本场辩论结束"}
                </h2>
                <p>
                  {session.finish_reason === "draw"
                    ? "本场平局"
                    : session.finish_reason === "conceded"
                      ? `你已认输 · ${sideLabel(session.winner!)}获胜`
                      : `${sideLabel(session.winner!)}获胜`}{" "}
                  ·{" "}
                  {Math.max(1, Math.ceil((session.scored_turns || lastMessage?.sequence || 1) / 2))}{" "}
                  轮交锋
                </p>
              </div>
              <DebateStage session={session} scoreEvents={playback.events} />
              {session.recap ? (
                <div className="debate-recap">
                  <section>
                    <h3>
                      <UIIcon name="target" />
                      关键论证
                    </h3>
                    <p>{session.recap.key_argument}</p>
                  </section>
                  <section>
                    <h3>
                      <UIIcon name="book" />
                      值得补充
                    </h3>
                    <p>{session.recap.improvement}</p>
                  </section>
                  <section>
                    <h3>
                      <UIIcon name="cap" />
                      知识收获
                    </h3>
                    <p>{session.recap.takeaway}</p>
                  </section>
                  <div className="debate-related">
                    {session.recap.learning_items.map((item) => (
                      <PressButton
                        key={item.kp_id}
                        disabled={!session.outline_id}
                        onClick={() => navigate(`/outlines/${session.outline_id}`)}
                      >
                        {session.topic?.knowledge_points?.find((kp) => kp.id === item.kp_id)
                          ?.title ?? session.goal_name}
                        <UIIcon name="next" width="14" height="14" />
                      </PressButton>
                    ))}
                  </div>
                </div>
              ) : (
                <p className="debate-meta" role="status">
                  {session.error ? "复盘暂未完成，可重试整理" : "正在整理本场复盘…"}
                </p>
              )}
              <PressButton className="debate-primary" onClick={() => setRecords(true)}>
                查看完整记录
              </PressButton>
              <PressButton className="debate-text-button" onClick={back}>
                换个辩题
              </PressButton>
            </>
          )}
        </>
      )}
      {help && (
        <Rules fixed={session ? !!session.round_limit : true} onClose={() => setHelp(false)} />
      )}
      {records && session && <DebateRecords session={session} onClose={() => setRecords(false)} />}
      {details && session && (
        <BottomSheet
          title={session.status === "ready" ? "辩题说明" : "裁判点评"}
          onClose={() => setDetails(false)}
        >
          <div className="debate-rules">
            <AIGeneratedNotice />
            {session.status !== "ready" && <p>{judging?.reason ?? "发言后可查看裁判点评"}</p>}
            {judging?.verification && (
              <>
                <h3>事实核验</h3>
                <p>{judging.verification.findings}</p>
              </>
            )}
            <h3>本场情境</h3>
            <p>{session.topic?.context}</p>
            <h3>讨论边界</h3>
            {session.topic?.boundaries.map((line) => (
              <p key={line}>{line}</p>
            ))}
            {session.sources.length > 0 && (
              <>
                <h3>参考资料</h3>
                {session.sources.map((source, i) => (
                  <a
                    key={`${source.url}:${i}`}
                    href={/^https?:\/\//i.test(source.url) ? source.url : undefined}
                    target="_blank"
                    rel="noreferrer"
                  >
                    {source.title}
                  </a>
                ))}
              </>
            )}
          </div>
        </BottomSheet>
      )}
      <AlertDialog
        open={concede}
        title="结束本场辩论？"
        description="认输后将判定对方获胜，并为你整理本场复盘。暂时离开可以直接返回，不会判负。"
        confirmText="认输并复盘"
        cancelText="继续辩论"
        onCancel={() => setConcede(false)}
        pending={pending}
        onConfirm={() =>
          void act(() => concedeDebate(id)).then((ok) => {
            if (ok) setConcede(false);
          })
        }
      />
    </div>
  );
}

function Preparing({ session, onLeave }: { session: DebateSession; onLeave: () => void }) {
  const phase = session.phase === "researching" ? 1 : session.phase === "polishing" ? 2 : 0;
  const labels = [session.custom_title ? "校验辩题" : "设计辩题", "查阅资料", "审查辩题"];
  return (
    <div className="debate-preparing">
      <DebatePreparingScene
        mascot={session.user_mascot}
        phase={phase === 1 ? "researching" : phase === 2 ? "polishing" : "designing"}
      />
      <h2>
        {session.custom_title && phase === 0
          ? "正在校验辩题"
          : (phaseLabels[session.phase] ?? "正在设计辩题")}
      </h2>
      <p>
        {phase === 0
          ? session.custom_title
            ? "确认双方都能论证，再完善场景与边界"
            : "结合学习目标，挑选适合交锋的问题"
          : phase === 1
            ? "核对关键事实，准备双方论证的依据"
            : "检查讨论边界与双方立场是否合理"}
      </p>
      <ol className="debate-progress">
        {labels.map((label, i) => (
          <li key={label} data-state={i < phase ? "done" : i === phase ? "active" : "waiting"}>
            <span>{i < phase ? <UIIcon name="check" width="14" height="14" /> : <i />}</span>
            <div>
              <strong>{label}</strong>
              {i === phase && (
                <small>
                  {phase === 0
                    ? "明确情境与讨论范围"
                    : phase === 1
                      ? "正在阅读相关资料"
                      : "核对事实、可辩性与双方立场"}
                </small>
              )}
            </div>
          </li>
        ))}
      </ol>
      <p className="debate-meta">可先离开，稍后回来查看</p>
      <PressButton className="debate-secondary" onClick={onLeave}>
        稍后查看
      </PressButton>
    </div>
  );
}
