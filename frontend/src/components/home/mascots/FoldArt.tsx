/** 折纸生物：长短折耳、奶白纸面与靛蓝背面，折线在小尺寸下仍能辨认。 */
import { useId, type FC } from "react";

const FoldArt: FC = () => {
  const uid = useId().replace(/[^a-zA-Z0-9]/g, "");
  const paper = `foldPaper-${uid}`;
  const blue = `foldBlue-${uid}`;
  return (
    <>
      <span className="home-mascot-shadow" aria-hidden="true" />
      <svg className="home-mascot-svg home-mascot-svg--fold" viewBox="0 0 64 64" aria-hidden="true">
        <defs>
          <linearGradient id={paper} x1="0" y1="0" x2="0.8" y2="1">
            <stop stopColor="#fffdf5" />
            <stop offset="1" stopColor="#d8cfc1" />
          </linearGradient>
          <linearGradient id={blue} x1="0" y1="0" x2="1" y2="1">
            <stop stopColor="#7274e3" />
            <stop offset="1" stopColor="#343b9b" />
          </linearGradient>
        </defs>
        <g className="home-mascot-fold-tail">
          <path d="M26 43 5 38 10 59 30 55Z" fill={`url(#${blue})`} />
          <path d="m5 38 12 14-7 7Z" fill="#a4a6ec" />
        </g>
        <g className="home-mascot-fold-ear">
          <path d="m13 30 2-27 16 26Z" fill={`url(#${paper})`} stroke="#c4bbae" strokeWidth="0.6" />
          <path d="m15 3 5 26 11 0Z" fill={`url(#${blue})`} />
          <path d="m15 3-2 27 7-1Z" fill="#f8f2e5" />
        </g>
        <path d="m41 30 17-17-5 23Z" fill={`url(#${paper})`} stroke="#c4bbae" strokeWidth="0.6" />
        <path d="m58 13-5 23-7-8Z" fill={`url(#${blue})`} />
        <g className="home-mascot-fold-body">
          <path
            d="M26 37 47 40 54 59 16 59Z"
            fill={`url(#${paper})`}
            stroke="#c4bbae"
            strokeWidth="0.6"
          />
          <path d="m35 43 19 16H30Z" fill={`url(#${blue})`} />
          <path d="m26 37 9 6-19 16Z" fill="#fffaf0" />
          <path d="m47 40 7 19-10-8Z" fill="#c2b8aa" />
        </g>
        <g className="home-mascot-fold-face">
          <path
            d="m12 26 25-9 19 19-24 14Z"
            fill={`url(#${paper})`}
            stroke="#c4bbae"
            strokeWidth="0.6"
            strokeLinejoin="round"
          />
          <path d="m12 26 20 24-5-21Z" fill="#e5dccd" />
          <path d="m12 26 25-9-10 12Z" fill="#fffdf7" />
          <path d="m27 29 10-12 19 19-24 14Z" fill="#f7f0e4" />
          <g className="home-mascot-eyes" fill="#373040">
            <ellipse cx="32" cy="33.5" rx="1.8" ry="2.5" transform="rotate(-14 32 33.5)" />
            <ellipse cx="43" cy="35.5" rx="1.8" ry="2.5" transform="rotate(-14 43 35.5)" />
          </g>
          <path
            d="m36 40 2 1 2-1"
            fill="none"
            stroke="#877970"
            strokeWidth="0.8"
            strokeLinecap="round"
          />
        </g>
      </svg>
    </>
  );
};

export default FoldArt;
