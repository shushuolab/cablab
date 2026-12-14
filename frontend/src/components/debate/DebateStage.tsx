import type { CSSProperties } from "react";
import PressButton from "@/components/ui/PressButton";
import UIIcon from "@/components/ui/UIIcon";
import VictoryScale from "./VictoryScale";
export { default as VictoryScale } from "./VictoryScale";
import MascotArt from "@/components/home/MascotArt";
import type { MascotId } from "@/types/mascot";
import { sideLabel, type DebateSession } from "@/services/debate";
import { eventScores, relativeBalance } from "./scoreGeometry";
import type { ScorePlayback } from "./useScorePlayback";
import type { DebateScoreEvent } from "@/services/debate";

export function DebateMascot({
  variant,
  motion = "idle",
  facing = "right",
}: {
  variant: MascotId;
  motion?: "idle" | "speaking" | "thinking" | "win" | "lose";
  facing?: "left" | "right";
}) {
  return (
    <span
      className="debate-mascot"
      data-mascot={variant}
      data-motion={motion}
      data-facing={facing}
      aria-hidden="true"
    >
      <span className="debate-mascot-facing">
        <span className="debate-mascot-art">
          <MascotArt variant={variant} />
        </span>
        {motion === "speaking" && (
          <span className="debate-sound">
            <i />
            <i />
            <i />
          </span>
        )}
        {motion === "win" && (
          <span className="debate-celebrate">
            <i />
            <i />
            <i />
          </span>
        )}
      </span>
    </span>
  );
}

export default function DebateStage({
  session,
  choosing = false,
  onJudge,
  scoreEvents,
  activeScore = null,
  onScorePhaseEnd,
}: {
  session: DebateSession;
  choosing?: boolean;
  onJudge?: () => void;
  scoreEvents?: DebateScoreEvent[];
  activeScore?: ScorePlayback | null;
  onScorePhaseEnd?: (id: string, phase: ScorePlayback["phase"]) => void;
}) {
  const latest = session.messages.at(-1);
  const won = session.winner === session.user_side;
  const fixed = !!session.round_limit;
  const events = scoreEvents ?? session.score_events ?? [];
  const totals = eventScores(events);
  const userSide = session.user_side ?? "pro";
  const difference = totals[userSide] - totals[userSide === "pro" ? "con" : "pro"];
  const relative = fixed
    ? relativeBalance(events, userSide)
    : session.balance * (session.user_side === "con" ? -1 : 1);
  const lead = session.balance >= 0 ? "pro" : "con";
  const status = fixed
    ? difference === 0
      ? session.status === "finished"
        ? "双方得分持平"
        : "双方暂时持平"
      : difference > 0
        ? `你领先 ${difference} 分`
        : `你落后 ${-difference} 分`
    : session.match_point
      ? `${sideLabel(session.match_point)}赛点 · 最后回应机会`
      : Math.abs(session.balance) < 8
        ? "双方势均力敌"
        : `${sideLabel(lead)}${Math.abs(session.balance) >= 36 ? "明显领先" : "稍占优势"}`;
  const userMotion = session.winner
    ? won
      ? "win"
      : "lose"
    : session.phase === "assisting"
      ? "thinking"
      : latest?.origin !== "opponent" && latest
        ? "speaking"
        : "idle";
  const opponentMotion = session.winner
    ? won
      ? "lose"
      : "win"
    : session.phase === "opponent"
      ? "thinking"
      : latest?.origin === "opponent"
        ? "speaking"
        : "idle";
  return (
    <div
      className={`debate-stage${choosing ? " debate-stage--choosing" : ""}${fixed && !choosing ? " debate-stage--rounds" : ""}`}
    >
      {choosing ? (
        <div className="debate-topic-overlay">
          <span className="debate-topic-label">本场辩题</span>
          <h2>{session.topic?.title}</h2>
          <p>{session.topic?.context_label || session.topic?.context}</p>
        </div>
      ) : (
        session.status !== "finished" && (
          <PressButton
            className="debate-scale-label"
            onClick={onJudge}
            aria-label="胜利天平，查看裁判点评"
            aria-haspopup="dialog"
          >
            <span className="debate-scale-label-content">
              胜利天平
              <UIIcon name="next" className="debate-scale-label-chevron" width="12" height="12" />
            </span>
          </PressButton>
        )
      )}
      <div className="debate-stage-actors">
        <div className="debate-actor debate-actor--user">
          <DebateMascot
            key={`user:${latest?.id ?? "start"}`}
            variant={session.user_mascot}
            motion={choosing ? "idle" : userMotion}
          />
          {!choosing && <span>你 · {sideLabel(session.user_side ?? "pro")}</span>}
        </div>
        <VictoryScale
          balance={choosing ? 0 : fixed ? relative : session.winner ? (won ? 100 : -100) : relative}
          events={choosing || !fixed ? [] : events}
          userSide={userSide}
          active={activeScore}
          onPhaseDone={onScorePhaseEnd}
        />
        <div className="debate-actor debate-actor--opponent">
          <DebateMascot
            key={`opponent:${latest?.id ?? "start"}`}
            variant={session.opponent_mascot}
            facing="left"
            motion={choosing ? "idle" : opponentMotion}
          />
          {!choosing && <span>AI · {sideLabel(session.user_side === "pro" ? "con" : "pro")}</span>}
        </div>
      </div>
      {fixed && !choosing ? (
        <>
          {activeScore?.event.points === 0 && (
            <span className="debate-score-zero" role="status">
              本次未得分
            </span>
          )}
          <div className="debate-score-footer">
            <div className="debate-score-legend" aria-label="青色一分，紫色两分，金色三分">
              {[1, 2, 3].map((points) => (
                <span key={points}>
                  <i className={`debate-score-dot debate-score-dot--${points}`} />
                  {points} 分
                </span>
              ))}
            </div>
            <span className="debate-balance-status" role="status">
              {status}
            </span>
          </div>
        </>
      ) : (
        !choosing &&
        !session.winner && (
          <span
            className="debate-balance-status"
            role="status"
            style={{ "--balance": relative } as CSSProperties}
          >
            {status}
          </span>
        )
      )}
    </div>
  );
}
