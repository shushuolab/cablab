import { useId } from "react";
import { PreparingDeskBase, PreparingDeskTop, PreparingNotesStack } from "./PreparingDesk";

/** 保留身体镂空，用自然连接身体的厚实短爪翻页。 */
export default function HollowPreparingArt() {
  const uid = useId().replace(/[^a-zA-Z0-9]/g, "");
  const body = `lesson-hollow-body-${uid}`;
  const page = `lesson-hollow-page-${uid}`;
  return (
    <svg
      className="sound-preparing-scene"
      viewBox="0 0 240 180"
      aria-hidden="true"
      focusable="false"
    >
      <defs>
        <linearGradient id={body} x2=".8" y2="1">
          <stop stopColor="#514657" />
          <stop offset=".5" stopColor="#302936" />
          <stop offset="1" stopColor="#201c28" />
        </linearGradient>
        <linearGradient id={page} x2="1" y2=".2">
          <stop stopColor="#f4f0e8" />
          <stop offset=".65" stopColor="var(--color-bg)" />
          <stop offset="1" stopColor="#e3deef" />
        </linearGradient>
      </defs>
      <PreparingDeskBase />
      <path
        d="M62 130C58 108 62 77 74 59L78 34Q80 24 86 35L96 52C128 51 156 77 166 108l6 22q3 12-10 12h-15q-9 0-11-11l-2-9-35-2-7 16q-2 6-13 6H66q-9 0-4-12Zm40-42c-8 8-11 18-9 25q1 7 12 7h28q10 0 6-10c-9-16-18-24-28-26q-5-1-9 4Z"
        fill={`url(#${body})`}
        fillRule="evenodd"
      />
      <path
        d="M68 101c0-17 5-30 13-40m21-5c22 3 42 22 52 45"
        stroke="#a69aaf"
        strokeWidth="1.5"
        opacity=".28"
        strokeLinecap="round"
        fill="none"
      />
      <g className="lesson-hollow-face">
        <g className="lesson-hollow-eyes" fill="#fff0d4">
          <ellipse cx="81" cy="67" rx="3.5" ry="5.5" transform="rotate(-16 81 67)" />
          <ellipse cx="95" cy="62" rx="3.5" ry="5.5" transform="rotate(-16 95 62)" />
        </g>
        <path d="m106 68 5-2" stroke="#eaa48f" strokeWidth="3.5" strokeLinecap="round" />
      </g>
      <PreparingDeskTop />
      <PreparingNotesStack />
      <path d="m77 124 43 5 39-4 5 13-43 7-47-9Z" fill="#7775b2" />
      <path
        d="m80 119 42 8 35-7 4 14-40 7-44-8Z"
        fill="var(--color-bg)"
        stroke="var(--color-primary-border)"
        strokeWidth="1"
      />
      <path d="m122 127-1 14" stroke="#d7d0c3" strokeWidth="1.3" />
      <path
        d="m88 125 25 4m-27 1 23 4m22-4 19-4m-19 9 21-5"
        stroke="#c8c4ca"
        strokeWidth="1.3"
        strokeLinecap="round"
      />
      <g className="lesson-hollow-leaf">
        <path
          d="m122 127 34-13 3 16-38 11Z"
          fill={`url(#${page})`}
          stroke="var(--color-primary-border)"
          strokeWidth=".8"
        />
        <path
          d="m132 126 17-6m-17 11 19-6"
          stroke="#c4bde2"
          strokeWidth="1.2"
          strokeLinecap="round"
        />
      </g>
      <path d="m118 140 6 1-1 9-3-2-3 1Z" fill="var(--color-primary-light)" />
      <path d="M76 106c-8 4-10 14-5 20 4 4 13 5 18 1 5-4 2-10-4-12l-1-7Z" fill={`url(#${body})`} />
      <path d="m74 121 7 2" stroke="#84758f" strokeWidth="1.2" opacity=".5" strokeLinecap="round" />
      <g className="lesson-hollow-paw">
        <path
          d="M151 102c10 2 14 13 9 20-4 6-17 10-22 7-6-4-3-11 5-14l1-10Z"
          fill={`url(#${body})`}
        />
        <path
          d="M148 119q-6 3-7 5"
          stroke="#92819e"
          strokeWidth="1.2"
          opacity=".45"
          strokeLinecap="round"
          fill="none"
        />
      </g>
    </svg>
  );
}
