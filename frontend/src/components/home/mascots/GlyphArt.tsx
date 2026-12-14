/**
 * 活字精灵：不对称括号构成身体，悬浮短横与琥珀色眼睛构成表情。
 * 首页悬浮入口与空态创建卡共用；动作和减少动态效果由 home.css 控制。
 */

import { useId } from "react";
import type { FC } from "react";

const GlyphArt: FC = () => {
  const uid = useId().replace(/[^a-zA-Z0-9]/g, "");
  const inkId = `mascotInk-${uid}`;
  const accentId = `mascotAccent-${uid}`;
  const eyeId = `mascotEye-${uid}`;

  return (
    <>
      <span className="home-mascot-shadow" aria-hidden="true" />
      <svg
        className="home-mascot-svg home-mascot-svg--glyph"
        viewBox="0 0 64 64"
        aria-hidden="true"
      >
        <defs>
          <linearGradient id={inkId} x1="0" y1="0" x2="0.8" y2="1">
            <stop offset="0%" stopColor="#484351" />
            <stop offset="48%" stopColor="#292631" />
            <stop offset="100%" stopColor="#191820" />
          </linearGradient>
          <linearGradient id={accentId} x1="0" y1="0" x2="0.3" y2="1">
            <stop offset="0%" stopColor="#9c8aff" />
            <stop offset="100%" stopColor="#6450df" />
          </linearGradient>
          <linearGradient id={eyeId} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#f7c765" />
            <stop offset="100%" stopColor="#d49022" />
          </linearGradient>
        </defs>

        <g className="home-mascot-glyph-left">
          <path
            d="M22 15 30 20C19 30 18 37 28 48L27 57 14 57 12 52 17 47C7 35 11 24 22 15Z"
            fill="#82749d"
            transform="translate(1.2 1.2)"
          />
          <path
            d="M22 15 30 20C19 30 18 37 28 48L27 57 14 57 12 52 17 47C7 35 11 24 22 15Z"
            fill={`url(#${inkId})`}
          />
          <path
            d="m22 16 5.5 3.5M13.8 52.4l2.1 2.7h8.8"
            fill="none"
            stroke="#ffffff"
            strokeWidth="0.7"
            opacity="0.18"
            strokeLinecap="round"
          />
        </g>

        <g className="home-mascot-glyph-right">
          <path
            d="m39 18 8-4c12 12 13 24 2 36l4 4-2 5-14-1v-9c11-12 12-19 2-31Z"
            fill="#82749d"
            transform="translate(1.2 1.2)"
          />
          <path
            d="m39 18 8-4c12 12 13 24 2 36l4 4-2 5-14-1v-9c11-12 12-19 2-31Z"
            fill={`url(#${inkId})`}
          />
          <path
            d="m42 18 4.5-2.3c5 5.1 8 10.5 8.1 16M39 56l10 .8"
            fill="none"
            stroke="#ffffff"
            strokeWidth="0.7"
            opacity="0.18"
            strokeLinecap="round"
          />
        </g>

        <g className="home-mascot-glyph-gaze">
          <g className="home-mascot-eyes">
            <rect x="28" y="29" width="4.4" height="8.6" rx="1.7" fill={`url(#${eyeId})`} />
            <rect x="37.3" y="28" width="4.4" height="8.6" rx="1.7" fill={`url(#${eyeId})`} />
          </g>
        </g>

        <g className="home-mascot-glyph-brow">
          <g transform="rotate(-12 33 8)">
            <rect x="22.6" y="4.8" width="22" height="7.2" rx="1.9" fill="#4e3db9" />
            <rect x="22" y="3.5" width="22" height="7.2" rx="1.9" fill={`url(#${accentId})`} />
            <path d="M24 4.5h16" stroke="#d8ceff" strokeWidth="0.7" opacity="0.7" />
          </g>
        </g>
      </svg>
    </>
  );
};

export default GlyphArt;
