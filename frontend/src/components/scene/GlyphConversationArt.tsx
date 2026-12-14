import { useId } from "react";
import type { DialoguePeriod } from "./dialogueLighting";

/** Large conversation pose: the same punctuation body, with softer lit edges. */
export default function GlyphConversationArt({ period = "morning" }: { period?: DialoguePeriod }) {
  const id = useId().replace(/:/g, "");
  const ink = `conversation-ink-${id}`;
  const violet = `conversation-violet-${id}`;
  const amber = `conversation-amber-${id}`;
  const rightLight = period === "night";
  const inkColors =
    period === "night"
      ? ["#8d7050", "#5d4c43", "#353542", "#242733"]
      : period === "day"
        ? ["#817d7a", "#5b595e", "#403e47", "#292833"]
        : ["#81746e", "#5c5352", "#413b40", "#2d2931"];
  return (
    <>
      <span className="home-mascot-shadow" />
      <svg
        className="home-mascot-svg home-mascot-svg--glyph"
        viewBox="0 0 64 64"
        aria-hidden="true"
      >
        <defs>
          <radialGradient id={ink} cx={rightLight ? ".86" : ".18"} cy=".12" r="1.05">
            <stop stopColor={inkColors[0]} />
            <stop offset=".26" stopColor={inkColors[1]} />
            <stop offset=".66" stopColor={inkColors[2]} />
            <stop offset="1" stopColor={inkColors[3]} />
          </radialGradient>
          <linearGradient
            id={violet}
            x1={rightLight ? ".85" : ".2"}
            y1="0"
            x2={rightLight ? ".1" : ".7"}
            y2="1"
          >
            <stop stopColor="#b6a7ff" />
            <stop offset=".3" stopColor="#9782fa" />
            <stop offset="1" stopColor="#6c52dd" />
          </linearGradient>
          <linearGradient
            id={amber}
            x1={rightLight ? "1" : "0"}
            y1="0"
            x2={rightLight ? ".2" : ".7"}
            y2="1"
          >
            <stop stopColor="#ffe17b" />
            <stop offset=".3" stopColor="#ffcc48" />
            <stop offset="1" stopColor="#edae25" />
          </linearGradient>
        </defs>
        <g className="home-mascot-glyph-left">
          <path
            d="M21 16Q22 15 23 16L28 19Q29 20 28 21C18 31 18 38 26 46Q27 47 27 49L26 56Q26 57 24 57H15Q13 57 13 55L15 50Q16 48 17 47C8 35 11 25 21 16Z"
            fill={`url(#${ink})`}
          />
        </g>
        <g className="home-mascot-glyph-right">
          <path
            d="m40 18 6-3q1-.5 2 .5c11 12 12 24 2 35l3 4q1 1 .2 2.3l-.5 1q-.5 1-2 1l-12-.7q-1.5-.1-1.5-1.5V50q0-1 1-2c10-11 10-18 1-29q-.5-.6.8-1Z"
            fill={`url(#${ink})`}
          />
        </g>
        <g className="home-mascot-glyph-gaze">
          <g className="home-mascot-eyes">
            <rect x="28" y="29" width="4.5" height="8.6" rx="2" fill={`url(#${amber})`} />
            <rect x="37.3" y="29" width="4.5" height="8.6" rx="2" fill={`url(#${amber})`} />
            <path
              d="M29.2 30h1.4m7.9 0H40"
              stroke="#fff2bb"
              strokeWidth=".5"
              opacity=".7"
              strokeLinecap="round"
            />
          </g>
        </g>
        <g className="home-mascot-glyph-brow">
          <g transform="rotate(-12 33 8)">
            <rect x="23" y="5" width="22" height="7" rx="2" fill="#5f47c5" />
            <rect x="22" y="3.5" width="22" height="7.2" rx="2" fill={`url(#${violet})`} />
          </g>
        </g>
      </svg>
    </>
  );
}
