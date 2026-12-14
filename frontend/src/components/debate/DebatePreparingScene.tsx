import { useId } from "react";
import type { MascotId } from "@/types/mascot";

type PreparationPhase = "designing" | "researching" | "polishing";

/** 三套独立工作姿态；道具、视线和身体部件共享同一动作时间线。 */
export default function DebatePreparingScene({
  mascot,
  phase,
}: {
  mascot: MascotId;
  phase: PreparationPhase;
}) {
  const id = `debate-preparing-${useId().replace(/[^a-zA-Z0-9]/g, "")}`;
  const fill = (name: string) => `url(#${id}-${name})`;
  return (
    <div className="debate-preparing-scene" data-phase={phase} data-mascot={mascot}>
      <svg
        className="debate-preparing-art"
        viewBox="0 0 360 230"
        aria-hidden="true"
        focusable="false"
      >
        <defs>
          <linearGradient id={`${id}-ink`} x2=".85" y2="1">
            <stop stopColor="#514955" />
            <stop offset=".45" stopColor="#302b37" />
            <stop offset="1" stopColor="#1d1924" />
          </linearGradient>
          <linearGradient id={`${id}-purple`} x2=".3" y2="1">
            <stop stopColor="#ad9bff" />
            <stop offset=".5" stopColor="#8c75ed" />
            <stop offset="1" stopColor="#6550c6" />
          </linearGradient>
          <linearGradient id={`${id}-eye`} x2="0" y2="1">
            <stop stopColor="#ffd987" />
            <stop offset="1" stopColor="#d89829" />
          </linearGradient>
          <linearGradient id={`${id}-paper`} x2=".2" y2="1">
            <stop stopColor="#fffdf7" />
            <stop offset="1" stopColor="#e4d9cc" />
          </linearGradient>
          <linearGradient id={`${id}-indigo`} x2="1" y2="1">
            <stop stopColor="#9391ec" />
            <stop offset="1" stopColor="#454b9f" />
          </linearGradient>
          <linearGradient id={`${id}-pages`} x2=".3" y2="1">
            <stop stopColor="#fffefc" />
            <stop offset="1" stopColor="#e8e0ed" />
          </linearGradient>
          <linearGradient id={`${id}-glass`} x2=".8" y2="1">
            <stop stopColor="#ffffff" stopOpacity=".9" />
            <stop offset="1" stopColor="#d1cbff" stopOpacity=".25" />
          </linearGradient>
          <filter id={`${id}-shadow`} x="-.5" y="-1" width="2" height="3">
            <feGaussianBlur stdDeviation="3" />
          </filter>
        </defs>
        <ellipse
          cx="118"
          cy="207"
          rx="43"
          ry="5"
          fill="#756172"
          opacity=".17"
          filter={fill("shadow")}
        />
        <ellipse
          cx="251"
          cy="210"
          rx="50"
          ry="5"
          fill="#756172"
          opacity=".13"
          filter={fill("shadow")}
        />

        <g transform="translate(63 90) scale(1.92)">
          <g className="debate-prep-character">
            {mascot === "glyph" && (
              <>
                <g className="debate-prep-glyph-left">
                  <path
                    d="M22 15 30 20C19 30 18 37 28 48L27 57 14 57 12 52 17 47C7 35 11 24 22 15Z"
                    fill="#8b7ca3"
                    transform="translate(1.2 1.2)"
                  />
                  <path
                    d="M22 15 30 20C19 30 18 37 28 48L27 57 14 57 12 52 17 47C7 35 11 24 22 15Z"
                    fill={fill("ink")}
                  />
                  <path
                    d="m22 16 5.5 3.5M13.8 52.4l2.1 2.7h8.8"
                    fill="none"
                    stroke="#ffffff"
                    strokeWidth=".7"
                    opacity=".2"
                  />
                </g>
                <g className="debate-prep-glyph-right">
                  <path
                    d="m39 18 8-4c12 12 13 24 2 36l4 4-2 5-14-1v-9c11-12 12-19 2-31Z"
                    fill="#8b7ca3"
                    transform="translate(1.2 1.2)"
                  />
                  <path
                    d="m39 18 8-4c12 12 13 24 2 36l4 4-2 5-14-1v-9c11-12 12-19 2-31Z"
                    fill={fill("ink")}
                  />
                  <path
                    d="m42 18 4.5-2.3c5 5.1 8 10.5 8.1 16M39 56l10 .8"
                    fill="none"
                    stroke="#fff"
                    strokeWidth=".7"
                    opacity=".2"
                  />
                </g>
                <g className="debate-prep-gaze">
                  <g className="debate-prep-eyes" fill={fill("eye")}>
                    <rect x="29" y="29" width="4.4" height="8.6" rx="1.7" />
                    <rect x="38.3" y="28" width="4.4" height="8.6" rx="1.7" />
                  </g>
                </g>
                <g className="debate-prep-brow">
                  <rect x="23.6" y="5.8" width="22" height="7.2" rx="1.9" fill="#5440b3" />
                  <rect x="23" y="4.5" width="22" height="7.2" rx="1.9" fill={fill("purple")} />
                  <path d="M25 5.5h16" stroke="#e5dcff" strokeWidth=".7" opacity=".8" />
                </g>
              </>
            )}
            {mascot === "fold" && (
              <>
                <g className="debate-prep-tail">
                  <path d="M26 43 5 38 10 59 30 55Z" fill={fill("indigo")} />
                  <path d="m5 38 12 14-7 7Z" fill="#b0adef" />
                </g>
                <g className="debate-prep-ear">
                  <path
                    d="m13 30 2-27 16 26Z"
                    fill={fill("paper")}
                    stroke="#c4bbae"
                    strokeWidth=".6"
                  />
                  <path d="m15 3 5 26 11 0Z" fill={fill("indigo")} />
                  <path d="m15 3-2 27 7-1Z" fill="#f8f2e5" />
                </g>
                <path
                  d="m41 30 17-17-5 23Z"
                  fill={fill("paper")}
                  stroke="#c4bbae"
                  strokeWidth=".6"
                />
                <path d="m58 13-5 23-7-8Z" fill={fill("indigo")} />
                <path
                  d="M26 37 47 40 54 59 16 59Z"
                  fill={fill("paper")}
                  stroke="#c4bbae"
                  strokeWidth=".6"
                />
                <path d="m35 43 19 16H30Z" fill={fill("indigo")} />
                <path d="m26 37 9 6-19 16Z" fill="#fffaf0" />
                <g className="debate-prep-face">
                  <path
                    d="m12 26 25-9 19 19-24 14Z"
                    fill={fill("paper")}
                    stroke="#c4bbae"
                    strokeWidth=".6"
                    strokeLinejoin="round"
                  />
                  <path d="m12 26 20 24-5-21Z" fill="#e5dccd" />
                  <path d="m12 26 25-9-10 12Z" fill="#fffdf7" />
                  <path d="m27 29 10-12 19 19-24 14Z" fill="#f7f0e4" />
                  <g className="debate-prep-gaze">
                    <g className="debate-prep-eyes" fill="#373040">
                      <ellipse cx="32" cy="33.5" rx="1.8" ry="2.5" />
                      <ellipse cx="43" cy="35.5" rx="1.8" ry="2.5" />
                    </g>
                  </g>
                  <path
                    d="m36 40 2 1 2-1"
                    fill="none"
                    stroke="#877970"
                    strokeWidth=".8"
                    strokeLinecap="round"
                  />
                </g>
              </>
            )}
            {mascot === "hollow" && (
              <g className="debate-prep-hollow-body">
                <path
                  d="M9 52C8 43 9 28 16 19L18 8Q19 3 22 8L26 16C41 17 54 29 57 44L59 53Q60 59 53 59H47Q43 59 43 54L42 50 26 48 23 55Q22 59 16 59H12Q7 59 9 52ZM26 30C23 34 22 40 23 43Q24 46 28 46L41 46Q46 46 43 41C39 35 34 29 29 28Q27 28 26 30Z"
                  fill={fill("ink")}
                  fillRule="evenodd"
                />
                <path
                  d="M13 38c0-8 3-15 7-18M29 19c10 2 19 10 23 21"
                  fill="none"
                  stroke="#c1b1cc"
                  strokeWidth=".8"
                  opacity=".25"
                />
                <g className="debate-prep-gaze">
                  <g className="debate-prep-eyes" fill="#fff0d4">
                    <ellipse cx="18" cy="26.5" rx="1.9" ry="3" transform="rotate(-16 18 26.5)" />
                    <ellipse cx="25.5" cy="24" rx="1.9" ry="3" transform="rotate(-16 25.5 24)" />
                  </g>
                  <path
                    d="m30.5 27 3-1.4"
                    stroke="#eaa48f"
                    strokeWidth="2.1"
                    strokeLinecap="round"
                  />
                </g>
              </g>
            )}
          </g>
        </g>

        {phase === "designing" && (
          <g className="debate-prep-book">
            <path d="M198 182q22-12 48-1 24-14 48-5l8 31q-24-6-56 4-26-9-53-1Z" fill="#6750ba" />
            <path d="M198 179q24-11 48-1 25-13 48-5l8 30q-27-6-56 4-26-10-53-1Z" fill="#a08bdc" />
            <path
              d="M200 176q23-12 46-1 24-12 47-5l7 30q-27-5-54 4-25-10-51-2Z"
              fill={fill("pages")}
            />
            <path d="M246 175v29" stroke="#c4b5d8" strokeWidth="1.5" />
            <path
              d="m205 183q17-6 33-1m-34 8q19-6 34 0m-35 7q18-4 35 1m15-15q18-7 34-5m-33 13q18-6 35-4m-35 11q19-5 36-3"
              fill="none"
              stroke="#d9cfdf"
              strokeWidth="1"
            />
            <g className="debate-prep-page">
              <path
                d="M246 175q24-15 44-9l10 32q-25-5-54 6Z"
                fill={fill("pages")}
                stroke="#e1d8e7"
                strokeWidth=".7"
              />
              <path
                d="m254 180q15-7 29-7m-29 14q17-7 31-6m-30 13q17-5 32-6"
                fill="none"
                stroke="#d5cadd"
                strokeWidth="1"
              />
            </g>
            <g
              className="debate-prep-idea"
              fill="none"
              stroke="#9985ea"
              strokeWidth="2.8"
              strokeLinecap="round"
            >
              <path d="m174 91 5-7m2 17 8-2m-16 12 6 4" />
            </g>
          </g>
        )}

        {phase !== "designing" && (
          <>
            <g className="debate-prep-papers">
              <path d="m205 179 49 1-5 29-51-1Z" fill="#b9a9dd" />
              <path d="m205 176 49 1-5 29-51-1Z" fill={fill("pages")} stroke="#d6cce5" />
              <path d="m253 182 42-4 7 27-43 5Z" fill="#b8a7db" />
              <path d="m254 179 41-4 6 27-43 5Z" fill={fill("pages")} stroke="#d6cce5" />
              <path
                d="m214 184 26 1m-27 7 24 1m-24 7 20 1m48-16 26-2m-25 9 24-2m-22 9 16-1"
                stroke="#cbbde0"
                strokeWidth="1.5"
                strokeLinecap="round"
              />
            </g>
            {phase === "researching" ? (
              <g className="debate-prep-lens">
                <path d="m221 168-15 24" stroke="#5c45af" strokeWidth="10" strokeLinecap="round" />
                <path
                  d="m219 167-15 23"
                  stroke={fill("purple")}
                  strokeWidth="8"
                  strokeLinecap="round"
                />
                <circle
                  cx="235"
                  cy="147"
                  r="24"
                  fill={fill("glass")}
                  stroke="#6249b0"
                  strokeWidth="8"
                />
                <circle
                  cx="233.5"
                  cy="145"
                  r="24"
                  fill={fill("glass")}
                  stroke={fill("purple")}
                  strokeWidth="6.5"
                />
                <path
                  d="M217 142a17 17 0 0 1 21-12"
                  fill="none"
                  stroke="#f2ecff"
                  strokeWidth="2"
                  strokeLinecap="round"
                />
                <path
                  className="debate-prep-lens-glint"
                  d="m224 155 17-19"
                  stroke="white"
                  strokeWidth="4"
                  opacity=".45"
                  strokeLinecap="round"
                />
                <path
                  d="m266 126 7-7m-1 18 10-1"
                  stroke="#a38eea"
                  strokeWidth="2.5"
                  strokeLinecap="round"
                />
              </g>
            ) : (
              <g className="debate-prep-check-note">
                <path
                  d="m219 149 49-4 7 43-51 5Z"
                  fill={fill("pages")}
                  stroke="#c8bae0"
                  strokeWidth="1.3"
                />
                <path
                  d="m229 159 22-2m-20 10 29-3"
                  stroke="#cbbde0"
                  strokeWidth="1.5"
                  strokeLinecap="round"
                />
                <path
                  className="debate-prep-check"
                  d="m239 181 6 5 12-15"
                  fill="none"
                  stroke="#8470db"
                  strokeWidth="3"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
              </g>
            )}
          </>
        )}
      </svg>
    </div>
  );
}
