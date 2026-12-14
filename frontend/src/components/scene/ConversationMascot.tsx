import { useEffect, useId, useRef, type CSSProperties } from "react";
import MascotArt from "@/components/home/MascotArt";
import type { MascotId } from "@/types/mascot";
import type { TimedSentence } from "@/utils/speechTimeline";
import GlyphConversationArt from "./GlyphConversationArt";
import type { DialogueStyle } from "./dialogueStyles";
import { DIALOGUE_LIGHTING, type DialoguePeriod } from "./dialogueLighting";

export type CompanionState = "idle" | "listening" | "thinking" | "speaking";

/** Each body's own joints carry its gestures; no animation is baked into the room. */
export default function ConversationMascot({
  variant,
  state = "idle",
  playing = false,
  sentences = [],
  getTime,
  mood = "buddy",
  period = "morning",
}: {
  variant: MascotId;
  state?: CompanionState;
  playing?: boolean;
  sentences?: TimedSentence[];
  getTime?: () => number | null;
  mood?: DialogueStyle;
  period?: DialoguePeriod;
}) {
  const root = useRef<HTMLDivElement>(null);
  const light = `companion-light-${useId().replace(/[^a-zA-Z0-9]/g, "")}`;
  const lighting = DIALOGUE_LIGHTING[period];
  // White paper clips sooner than the dark bodies under neutral daylight.
  const exposure = variant === "fold" && period === "day" ? 0.84 : 1;
  const art = () =>
    variant === "glyph" ? (
      <GlyphConversationArt period={period} />
    ) : (
      <MascotArt variant={variant} />
    );

  useEffect(() => {
    const element = root.current;
    if (!element) return;
    let frame = 0;
    const tick = () => {
      const time = getTime?.() ?? null;
      const voicing =
        playing &&
        state === "speaking" &&
        (sentences.length === 0 ||
          (time !== null &&
            sentences.some((sentence) => time >= sentence.start && time < sentence.end)));
      if (element.dataset.voicing !== String(voicing)) element.dataset.voicing = String(voicing);
      if (playing && !document.hidden) frame = requestAnimationFrame(tick);
    };
    const visibility = () => {
      cancelAnimationFrame(frame);
      element.dataset.paused = String(document.hidden);
      tick();
    };
    visibility();
    document.addEventListener("visibilitychange", visibility);
    return () => {
      cancelAnimationFrame(frame);
      document.removeEventListener("visibilitychange", visibility);
    };
  }, [state, playing, sentences, getTime]);

  return (
    <div
      className="flow-companion"
      data-mascot={variant}
      data-state={state}
      data-mood={mood}
      data-lighting={period}
      ref={root}
      style={{ "--flow-surface-light": `url(#${light})` } as CSSProperties}
      aria-hidden="true"
    >
      <div className="flow-companion-body">{art()}</div>
      <div className="flow-companion-cast">
        <div className="flow-cast-shape">{art()}</div>
      </div>
      <span className="flow-contact-shadow" />
      <svg className="flow-light-defs" width="0" height="0" focusable="false">
        <defs>
          <filter
            id={light}
            x="-.15"
            y="-.15"
            width="1.3"
            height="1.3"
            colorInterpolationFilters="sRGB"
          >
            <feGaussianBlur in="SourceAlpha" stdDeviation="2.4" result="rounded" />
            <feDiffuseLighting
              in="rounded"
              surfaceScale="4"
              diffuseConstant="1"
              lightingColor={lighting.keyColor}
              result="daylight"
            >
              <feDistantLight azimuth={lighting.azimuth} elevation={lighting.elevation} />
            </feDiffuseLighting>
            <feComposite
              in="SourceGraphic"
              in2="daylight"
              operator="arithmetic"
              k1={lighting.diffuse * exposure}
              k2={lighting.ambient * exposure}
              k3="0"
              k4="0"
              result="surface"
            />
            <feSpecularLighting
              in="rounded"
              surfaceScale="3.6"
              specularConstant={lighting.sheen * exposure}
              specularExponent="10"
              lightingColor={lighting.sheenColor}
              result="sheen"
            >
              <feDistantLight azimuth={lighting.azimuth} elevation={lighting.elevation - 4} />
            </feSpecularLighting>
            <feComposite in="sheen" in2="SourceAlpha" operator="in" result="edge" />
            <feComposite
              in="surface"
              in2="edge"
              operator="arithmetic"
              k1="0"
              k2="1"
              k3=".65"
              k4="0"
              result="key-surface"
            />
            <feSpecularLighting
              in="rounded"
              surfaceScale="4"
              specularConstant={lighting.fill}
              specularExponent="7"
              lightingColor="#86aaff"
              result="window-sheen"
            >
              <feDistantLight azimuth="225" elevation="36" />
            </feSpecularLighting>
            <feComposite in="window-sheen" in2="SourceAlpha" operator="in" result="fill-edge" />
            <feComposite
              in="key-surface"
              in2="fill-edge"
              operator="arithmetic"
              k1="0"
              k2="1"
              k3=".65"
              k4="0"
              result="lit-surface"
            />
            <feComposite in="lit-surface" in2="SourceAlpha" operator="in" />
          </filter>
        </defs>
      </svg>
    </div>
  );
}
