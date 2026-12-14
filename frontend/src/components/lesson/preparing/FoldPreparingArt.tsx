import { useId } from "react";
import { PreparingDeskBase, PreparingDeskTop, PreparingNotesStack } from "./PreparingDesk";

/** 折纸翼与身体使用相同纸面，压页、执笔和耳朵分别沿折点运动。 */
export default function FoldPreparingArt() {
  const uid = useId().replace(/[^a-zA-Z0-9]/g, "");
  const paper = `lesson-fold-paper-${uid}`;
  const blue = `lesson-fold-blue-${uid}`;
  return (
    <svg
      className="sound-preparing-scene"
      viewBox="0 0 240 180"
      aria-hidden="true"
      focusable="false"
    >
      <defs>
        <linearGradient id={paper} x2=".8" y2="1">
          <stop stopColor="#fffdf5" />
          <stop offset="1" stopColor="#d8cfc1" />
        </linearGradient>
        <linearGradient id={blue} x2="1" y2="1">
          <stop stopColor="#8584ed" />
          <stop offset="1" stopColor="#41479e" />
        </linearGradient>
      </defs>
      <PreparingDeskBase />
      <path d="m88 114-48-9 13 36 43-5Z" fill={`url(#${blue})`} />
      <path d="m40 105 25 21-12 15Z" fill="#b3b4ef" />
      <path d="m99 90 43 10 18 42H77Z" fill={`url(#${paper})`} stroke="#c4bbae" strokeWidth=".7" />
      <path d="m118 106 42 36h-54Z" fill={`url(#${blue})`} />
      <path d="m99 90 19 16-41 36Z" fill="#fffaf0" />
      <g className="lesson-fold-head">
        <g className="lesson-fold-ear">
          <path d="m76 68 1-53 32 45Z" fill={`url(#${paper})`} stroke="#c4bbae" strokeWidth=".7" />
          <path d="m77 15 12 49 20-4Z" fill={`url(#${blue})`} />
          <path d="m77 15-1 53 13-4Z" fill="#fffdf7" />
        </g>
        <path d="m140 56 37-28-13 49Z" fill={`url(#${paper})`} stroke="#c4bbae" strokeWidth=".7" />
        <path d="m177 28-13 49-17-16Z" fill={`url(#${blue})`} />
        <path
          d="m73 59 53-22 43 42-52 28Z"
          fill={`url(#${paper})`}
          stroke="#c4bbae"
          strokeWidth=".8"
          strokeLinejoin="round"
        />
        <path d="m73 59 44 48-10-45Z" fill="#e4dac9" />
        <path d="m73 59 53-22-19 25Z" fill="#fffdf7" />
        <path d="m107 62 19-25 43 42-52 28Z" fill="#f8f1e5" />
        <g className="lesson-fold-eyes" fill="#373040">
          <ellipse cx="117" cy="72" rx="3" ry="4.3" transform="rotate(-14 117 72)" />
          <ellipse cx="139" cy="77" rx="3" ry="4.3" transform="rotate(-14 139 77)" />
        </g>
        <path
          d="m123 87 4 2 4-2"
          fill="none"
          stroke="#958478"
          strokeWidth="1.3"
          strokeLinecap="round"
        />
      </g>
      <PreparingDeskTop />
      <PreparingNotesStack />
      <path
        d="m80 119 40-3 41 11-8 14-38-9-44 4Z"
        fill="var(--color-bg)"
        stroke="var(--color-primary-border)"
        strokeWidth="1"
      />
      <path d="m120 116-5 16-1 6" fill="none" stroke="#d5d2ca" />
      <path d="m87 123 22-1m-24 6 19-1" stroke="#c4bfba" strokeWidth="1.4" strokeLinecap="round" />
      <path
        className="lesson-fold-ink"
        d="m129 123 18 5m-20-1 14 4m-16 0 12 3"
        stroke="var(--color-primary-light)"
        strokeWidth="1.4"
        strokeLinecap="round"
        fill="none"
      />
      <path
        d="m99 101-13 5-6 21 22-5 7-13Z"
        fill={`url(#${paper})`}
        stroke="#c4bbae"
        strokeWidth=".7"
      />
      <path d="m99 101-9 19 12 2 7-13Z" fill="#fdf7ec" />
      <path d="m80 127 10-7 12 2Z" fill="#7477c9" />
      <g className="lesson-fold-wing">
        <path
          d="m142 99 14 9-8 17-15-9-3-10Z"
          fill={`url(#${paper})`}
          stroke="#c4bbae"
          strokeWidth=".7"
        />
        <path d="m142 99-9 17 15 9-4-15Z" fill="#e1d8c9" />
        <path d="m151 111 10-26" stroke="#4f46a7" strokeWidth="4.5" strokeLinecap="round" />
        <path d="m151 111-3 8 6-6Z" fill="#c8ac84" />
        <path d="m148 119 2-4 2 1Z" fill="#373040" />
        <path d="m143 108 12-4 2 9-9 5Z" fill="#faf4e8" stroke="#c4bbae" strokeWidth=".7" />
        <path d="m143 108 7 4 7 1" stroke="#d6ccbc" strokeWidth=".8" fill="none" />
      </g>
    </svg>
  );
}
