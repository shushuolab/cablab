/** 负形小兽：身体中央真实镂空，眼睛落在偏侧的拱肩上。 */
import { useId, type FC } from "react";

const HollowArt: FC = () => {
  const uid = useId().replace(/[^a-zA-Z0-9]/g, "");
  const body = `hollowBody-${uid}`;
  return (
    <>
      <span className="home-mascot-shadow" aria-hidden="true" />
      <svg
        className="home-mascot-svg home-mascot-svg--hollow"
        viewBox="0 0 64 64"
        aria-hidden="true"
      >
        <defs>
          <linearGradient id={body} x1="0" y1="0" x2="0.8" y2="1">
            <stop stopColor="#514657" />
            <stop offset="0.5" stopColor="#302936" />
            <stop offset="1" stopColor="#201c28" />
          </linearGradient>
        </defs>
        <g className="home-mascot-hollow-body">
          <path
            d="M9 52C8 43 9 28 16 19L18 8Q19 3 22 8L26 16C41 17 54 29 57 44L59 53Q60 59 53 59H47Q43 59 43 54L42 50 26 48 23 55Q22 59 16 59H12Q7 59 9 52ZM26 30C23 34 22 40 23 43Q24 46 28 46L41 46Q46 46 43 41C39 35 34 29 29 28Q27 28 26 30Z"
            fill={`url(#${body})`}
            fillRule="evenodd"
          />
          <path
            d="M13 38c0-8 3-15 7-18M29 19c10 2 19 10 23 21"
            fill="none"
            stroke="#a69aaf"
            strokeWidth="0.8"
            opacity="0.27"
            strokeLinecap="round"
          />
          <path
            d="M12 56h7m28 0h7"
            stroke="#82718c"
            strokeWidth="0.8"
            opacity="0.3"
            strokeLinecap="round"
          />
          <g className="home-mascot-hollow-face">
            <g className="home-mascot-eyes" fill="#fff0d4">
              <ellipse cx="18" cy="26.5" rx="1.9" ry="3" transform="rotate(-16 18 26.5)" />
              <ellipse cx="25.5" cy="24" rx="1.9" ry="3" transform="rotate(-16 25.5 24)" />
            </g>
            <path d="m30.5 27 3-1.4" stroke="#eaa48f" strokeWidth="2.1" strokeLinecap="round" />
          </g>
        </g>
      </svg>
    </>
  );
};

export default HollowArt;
