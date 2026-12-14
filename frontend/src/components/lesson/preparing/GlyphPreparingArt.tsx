import { useId } from "react";
import { PreparingDeskBase, PreparingDeskTop, PreparingNotesStack } from "./PreparingDesk";

/** 括号本体整理卡片，不额外添加手臂。 */
export default function GlyphPreparingArt() {
  const uid = useId().replace(/[^a-zA-Z0-9]/g, "");
  const ink = `lesson-glyph-ink-${uid}`;
  const accent = `lesson-glyph-accent-${uid}`;
  const eye = `lesson-glyph-eye-${uid}`;
  return (
    <svg
      className="sound-preparing-scene"
      viewBox="0 0 240 180"
      aria-hidden="true"
      focusable="false"
    >
      <defs>
        <linearGradient id={ink} x2=".8" y2="1">
          <stop stopColor="#484351" />
          <stop offset=".55" stopColor="#292631" />
          <stop offset="1" stopColor="#191820" />
        </linearGradient>
        <linearGradient id={accent} x2=".3" y2="1">
          <stop stopColor="#9c8aff" />
          <stop offset="1" stopColor="#6450df" />
        </linearGradient>
        <linearGradient id={eye} x2="0" y2="1">
          <stop stopColor="#f7c765" />
          <stop offset="1" stopColor="#d49022" />
        </linearGradient>
      </defs>
      <PreparingDeskBase />
      <g className="lesson-glyph-left">
        <path
          d="m86 47 16 11C81 77 79 96 97 112l-4 23H66l-5-10 13-12C54 91 59 64 86 47Z"
          fill="#82749d"
          transform="translate(2 2)"
        />
        <path
          d="m86 47 16 11C81 77 79 96 97 112l-4 23H66l-5-10 13-12C54 91 59 64 86 47Z"
          fill={`url(#${ink})`}
        />
        <path
          d="m86 50 10 7M66 125l3 5h18"
          stroke="#c1b7d1"
          opacity=".35"
          strokeWidth="1.3"
          strokeLinecap="round"
          fill="none"
        />
      </g>
      <g className="lesson-glyph-right">
        <path
          d="m145 54 17-10c27 22 31 51 6 73l13 10-5 10-30-2-1-18c22-21 23-38 0-63Z"
          fill="#82749d"
          transform="translate(2 2)"
        />
        <path
          d="m145 54 17-10c27 22 31 51 6 73l13 10-5 10-30-2-1-18c22-21 23-38 0-63Z"
          fill={`url(#${ink})`}
        />
        <path
          d="m151 54 10-6c12 11 18 23 18 34m-29 47 22 2"
          stroke="#c1b7d1"
          opacity=".35"
          strokeWidth="1.3"
          strokeLinecap="round"
          fill="none"
        />
      </g>
      <g className="lesson-glyph-brow">
        <rect x="98" y="27" width="47" height="15" rx="4" fill="#4e3db9" />
        <rect x="96" y="24" width="47" height="15" rx="4" fill={`url(#${accent})`} />
        <path
          d="M101 27h34"
          stroke="#d8ceff"
          strokeWidth="1.4"
          opacity=".75"
          strokeLinecap="round"
        />
      </g>
      <g className="lesson-glyph-gaze">
        <g className="lesson-glyph-eyes" fill={`url(#${eye})`}>
          <rect x="109" y="62" width="8" height="17" rx="3.5" />
          <rect x="128" y="60" width="8" height="17" rx="3.5" />
        </g>
      </g>
      <PreparingDeskTop />
      <path d="m80 126 61-4 16 11-60 6Z" fill="#c7c7df" />
      <path
        d="m80 122 61-4 16 11-60 6Z"
        fill="var(--color-primary-surface)"
        stroke="var(--color-primary-border)"
      />
      <g className="lesson-glyph-card">
        <path
          d="m88 100 52-3 12 30-53 4Z"
          fill="var(--color-bg)"
          stroke="var(--color-primary-border)"
          strokeWidth="1.2"
          strokeLinejoin="round"
        />
        <path d="m94 100 5 31" stroke="#e3e2ec" />
        <rect
          x="103"
          y="104"
          width="20"
          height="5"
          rx="2"
          fill="#c7d2fe"
          transform="rotate(-3 103 104)"
        />
        <path
          d="m105 114 27-2m-25 8 21-2"
          stroke="#b6bdd5"
          strokeWidth="1.5"
          strokeLinecap="round"
        />
        <path
          className="lesson-glyph-mark"
          d="m132 106 3 3 5-7"
          stroke="var(--color-primary)"
          strokeWidth="2"
          strokeLinecap="round"
          strokeLinejoin="round"
          fill="none"
        />
      </g>
      <PreparingNotesStack />
      <path d="m182 124 12 1" stroke="#a5b4fc" strokeWidth="1.5" strokeLinecap="round" />
    </svg>
  );
}
