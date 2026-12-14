import { useEffect, useId, useMemo, useRef } from "react";
import type { DebateScoreEvent, DebateSide } from "@/services/debate";
import type { ScorePlayback } from "./useScorePlayback";
import {
  BALL_RADIUS,
  FLIGHT_MS,
  SETTLE_MS,
  landingPlan,
  landingPosition,
  type LandingPlan,
  ballSlot,
  flightPoint,
  scaleAngle,
  slotOnScale,
} from "./scoreGeometry";

type PhaseDone = (id: string, phase: ScorePlayback["phase"]) => void;

function FlyingScoreBall({
  active,
  target,
  fill,
  velocityX,
  onPhaseDone,
}: {
  active: ScorePlayback;
  target: { x: number; y: number };
  fill: string;
  velocityX: number;
  onPhaseDone?: PhaseDone;
}) {
  const node = useRef<SVGGElement>(null);
  const { x, y } = target;
  const initial = flightPoint(target, 0, velocityX);
  useEffect(() => {
    let finalFrame = 0;
    const animation = node.current!.animate(
      Array.from({ length: 121 }, (_, i) => {
        const t = i / 120,
          point = flightPoint({ x, y }, t, velocityX);
        return {
          transform: `translate(${point.x}px, ${point.y}px) scale(${0.75 + Math.min(1, t * 5) * 0.25})`,
          opacity: Math.min(1, t * 6),
          offset: t,
        };
      }),
      { duration: FLIGHT_MS, fill: "both", easing: "linear" },
    );
    void animation.finished
      .then(() => {
        finalFrame = requestAnimationFrame(() => onPhaseDone?.(active.event.id, "flight"));
      })
      .catch(() => {});
    return () => {
      cancelAnimationFrame(finalFrame);
      animation.cancel();
    };
  }, [active.startedAt, active.event.id, x, y, velocityX, onPhaseDone]);
  return (
    <g
      ref={node}
      data-flying-ball={active.event.id}
      data-target-x={target.x}
      data-target-y={target.y}
      transform={`translate(${initial.x} ${initial.y}) scale(.75)`}
      opacity="0"
    >
      <circle r={BALL_RADIUS} fill={fill} />
      <circle
        cx={-BALL_RADIUS * 0.26}
        cy={-BALL_RADIUS * 0.3}
        r={BALL_RADIUS * 0.22}
        fill="#fff"
        opacity=".65"
      />
    </g>
  );
}

function RestingScoreBall({
  index,
  left,
  active,
  fill,
  onPhaseDone,
}: {
  index: number;
  left: boolean;
  active: ScorePlayback | null;
  fill: string;
  onPhaseDone?: PhaseDone;
}) {
  const plan: LandingPlan = useMemo(() => landingPlan(index, left), [index, left]);
  const node = useRef<SVGGElement>(null);
  const startedAt = active?.phase === "impact" ? active.startedAt : null;
  const eventId = active?.event.id;
  useEffect(() => {
    if (startedAt === null || !eventId) return;
    let finalFrame = 0;
    const animation = node.current!.animate(
      Array.from({ length: 121 }, (_, i) => {
        const point = landingPosition(plan, i / 120);
        return {
          transform: `translate(${point.x - plan.slot.x}px, ${point.y - plan.slot.y}px)`,
          offset: i / 120,
        };
      }),
      { duration: SETTLE_MS, fill: "both", easing: "linear" },
    );
    void animation.finished
      .then(() => {
        finalFrame = requestAnimationFrame(() => onPhaseDone?.(eventId, "impact"));
      })
      .catch(() => {});
    return () => {
      cancelAnimationFrame(finalFrame);
      animation.cancel();
    };
  }, [plan, startedAt, eventId, onPhaseDone]);
  const point = startedAt === null ? plan.slot : plan.contact;
  return (
    <g
      ref={node}
      data-ball-pose={startedAt === null ? "rest" : "settling"}
      data-position-x={point.x}
      data-position-y={point.y}
      transform={`translate(${point.x - plan.slot.x} ${point.y - plan.slot.y})`}
    >
      <circle cx={plan.slot.x} cy={plan.slot.y} r={BALL_RADIUS} fill={fill} />
      <circle
        cx={plan.slot.x - BALL_RADIUS * 0.26}
        cy={plan.slot.y - BALL_RADIUS * 0.3}
        r={BALL_RADIUS * 0.22}
        fill="#fff"
        opacity=".65"
      />
    </g>
  );
}

/** 分层实体造型：金属立柱、圆截面横梁、球形轴帽、凹面托盘和斜切底座。 */
export default function VictoryScale({
  balance = 0,
  events = [],
  userSide = "pro",
  active = null,
  onPhaseDone,
}: {
  balance?: number;
  events?: DebateScoreEvent[];
  userSide?: DebateSide;
  active?: ScorePlayback | null;
  onPhaseDone?: PhaseDone;
}) {
  const id = `debate-scale-${useId().replace(/[^a-zA-Z0-9]/g, "")}`;
  const angle = scaleAngle(balance);
  const fill = (name: string) => `url(#${id}-${name})`;
  const flying =
    active?.phase === "flight" && active.event.points > 0 && active.event.side ? active : null;
  const plan = flying
    ? landingPlan(
        events.filter((event) => event.points > 0 && event.side === flying.event.side).length,
        flying.event.side === userSide,
      )
    : null;
  const destination =
    flying && plan ? slotOnScale(plan.contact, flying.event.side === userSide, angle) : null;
  return (
    <svg
      className="debate-scale"
      viewBox="0 0 160 112"
      aria-hidden="true"
      focusable="false"
      data-angle={angle}
    >
      <defs>
        {[1, 2, 3].map((points) => (
          <radialGradient key={points} id={`${id}-score-${points}`} cx=".3" cy=".24" r=".8">
            <stop stopColor="#fff" stopOpacity=".9" />
            <stop offset=".34" stopColor={`var(--debate-score-${points})`} />
            <stop offset="1" stopColor={`var(--debate-score-${points}-shade)`} />
          </radialGradient>
        ))}
        <linearGradient id={`${id}-column`} x1="0" y1="0" x2="1" y2="0">
          <stop stopColor="#b77a20" />
          <stop offset=".18" stopColor="#e9b647" />
          <stop offset=".43" stopColor="#fff0b1" />
          <stop offset=".64" stopColor="#f4cc68" />
          <stop offset="1" stopColor="#bd842b" />
        </linearGradient>
        <linearGradient id={`${id}-beam`} x1="0" y1="0" x2="0" y2="1">
          <stop stopColor="#fff0b0" />
          <stop offset=".3" stopColor="#f6d16e" />
          <stop offset=".67" stopColor="#e6b044" />
          <stop offset="1" stopColor="#b67b25" />
        </linearGradient>
        <radialGradient id={`${id}-ball`} cx=".32" cy=".23" r=".8">
          <stop stopColor="#fff7d0" />
          <stop offset=".35" stopColor="#f8d679" />
          <stop offset=".74" stopColor="#e5ae3c" />
          <stop offset="1" stopColor="#be842b" />
        </radialGradient>
        <linearGradient id={`${id}-base-top`} x1="0" y1="0" x2=".35" y2="1">
          <stop stopColor="#fff0b7" />
          <stop offset=".6" stopColor="#edc263" />
          <stop offset="1" stopColor="#d9a347" />
        </linearGradient>
        <linearGradient id={`${id}-base-front`} x1="0" y1="0" x2="0" y2="1">
          <stop stopColor="#e8b853" />
          <stop offset="1" stopColor="#bd852c" />
        </linearGradient>
        <linearGradient id={`${id}-bowl`} x1="0" y1="0" x2=".15" y2="1">
          <stop stopColor="#c3b5ff" />
          <stop offset=".28" stopColor="#a18be8" />
          <stop offset=".66" stopColor="#7d63c6" />
          <stop offset="1" stopColor="#554092" />
        </linearGradient>
        <radialGradient id={`${id}-inside`} cx=".5" cy=".1" r=".95">
          <stop stopColor="#6e57a9" />
          <stop offset=".6" stopColor="#a18ad9" />
          <stop offset="1" stopColor="#e2d8ff" />
        </radialGradient>
        <linearGradient id={`${id}-cord`} x1="0" y1="0" x2="1" y2="0">
          <stop stopColor="#7d7395" />
          <stop offset=".45" stopColor="#d6cee3" />
          <stop offset="1" stopColor="#9383ad" />
        </linearGradient>
        <filter id={`${id}-floor`} x="-.4" y="-1" width="1.8" height="3">
          <feGaussianBlur stdDeviation="2.1" />
        </filter>
      </defs>

      <ellipse
        cx="81"
        cy="104"
        rx="32"
        ry="3.8"
        fill="#71592d"
        opacity=".14"
        filter={fill("floor")}
      />
      <path d="m60 95 37-1 9 7-1 5H55l-1-5Z" fill="#b17e2f" opacity=".38" />
      <path d="m61 93 36 0 9 7-10 3H64l-10-3Z" fill={fill("base-top")} />
      <path d="M54 100h52v5H54Z" fill={fill("base-front")} />
      <path d="m56 100 10 1h28l10-1" fill="none" stroke="#ffe8a4" strokeWidth="1" opacity=".85" />
      <path d="m54 100 10 3v2H54Z" fill="#d39d3c" />
      <path d="m106 100-10 3v2h10Z" fill="#b37d28" />
      <ellipse cx="80" cy="93" rx="9" ry="3" fill="#c99338" />
      <path d="M75 30h10v63c0 3-10 3-10 0Z" fill={fill("column")} />
      <path d="M78 37v52" stroke="#fff0b5" strokeWidth="1.1" strokeLinecap="round" opacity=".8" />
      <ellipse cx="80" cy="92" rx="7" ry="2.4" fill={fill("base-top")} />
      <ellipse cx="80" cy="31" rx="5" ry="1.8" fill="#c38b30" />

      <g className="debate-scale-beam" style={{ transform: `rotate(${angle}deg)` }}>
        <rect x="24" y="30.1" width="112" height="6.5" rx="3.25" fill="#b5802b" opacity=".48" />
        <rect x="24" y="28.8" width="112" height="6.5" rx="3.25" fill={fill("beam")} />
        <path
          d="M28 30.2h104"
          stroke="#fff2ba"
          strokeWidth=".85"
          strokeLinecap="round"
          opacity=".9"
        />
        {[26, 134].map((x, panIndex) => (
          <g key={x} transform={`translate(${x} 33)`} data-pan={panIndex === 0 ? "left" : "right"}>
            <g className="debate-scale-pan" style={{ transform: `rotate(${-angle}deg)` }}>
              <path d="M0 1v29" stroke="#b4a8ca" strokeWidth=".9" />
              <path
                d="M0 1-24 37M0 1l24 36"
                fill="none"
                stroke={fill("cord")}
                strokeWidth="1.35"
                strokeLinecap="round"
              />
              <path d="M-24 37C-20 53 20 53 24 37Z" fill={fill("bowl")} />
              <path
                d="M-20 39c5 8 30 9 40 0"
                fill="none"
                stroke="#c8b8f3"
                strokeWidth=".65"
                opacity=".45"
              />
              <ellipse
                cy="37"
                rx="24"
                ry="4.3"
                fill={fill("inside")}
                stroke="#d7cbf1"
                strokeWidth=".8"
              />
              {events
                .filter(
                  (event) =>
                    event.points > 0 &&
                    event.side === (panIndex === 0 ? userSide : userSide === "pro" ? "con" : "pro"),
                )
                .map((event, index) => ({ event, index, slot: ballSlot(index) }))
                .sort((a, b) => a.slot.y - b.slot.y)
                .map(({ event, index, slot }) => (
                  <g
                    key={event.id}
                    data-score-ball={event.id}
                    data-slot={index}
                    data-points={event.points}
                    data-x={slot.x}
                    data-y={slot.y}
                    className="debate-score-ball"
                  >
                    <RestingScoreBall
                      onPhaseDone={onPhaseDone}
                      index={index}
                      left={panIndex === 0}
                      active={active?.event.id === event.id ? active : null}
                      fill={fill(`score-${event.points}`)}
                    />
                  </g>
                ))}
              <path d="M-24 37c3 5.3 45 5.4 48 0" fill="none" stroke="#ede5ff" strokeWidth="1" />
              <path
                d="M-16 34.3c8-2.5 20-2.6 28-.9"
                fill="none"
                stroke="#e9e0fc"
                strokeWidth=".7"
                opacity=".8"
              />
              <circle cy=".8" r="2.1" fill={fill("ball")} />
            </g>
            <circle cy="-1" r="3.4" fill={fill("ball")} />
          </g>
        ))}
      </g>
      <ellipse cx="80.6" cy="32.6" rx="7" ry="7.1" fill="#9f6d23" opacity=".2" />
      <circle cx="80" cy="31.8" r="7.3" fill={fill("ball")} />
      <ellipse
        cx="77.5"
        cy="28.5"
        rx="2.2"
        ry="1"
        fill="#fff6d2"
        opacity=".75"
        transform="rotate(-30 77.5 28.5)"
      />
      {flying && destination && plan && (
        <FlyingScoreBall
          onPhaseDone={onPhaseDone}
          key={flying.event.id}
          active={flying}
          target={destination}
          velocityX={plan.velocityX}
          fill={fill(`score-${flying.event.points}`)}
        />
      )}
    </svg>
  );
}
