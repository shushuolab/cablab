import { useMascotStore } from "@/stores/mascot";
import FoldPreparingArt from "./preparing/FoldPreparingArt";
import GlyphPreparingArt from "./preparing/GlyphPreparingArt";
import HollowPreparingArt from "./preparing/HollowPreparingArt";

const PREPARING_ART = {
  fold: FoldPreparingArt,
  glyph: GlyphPreparingArt,
  hollow: HollowPreparingArt,
};

/** Dedicated work poses preserve each companion's material and body structure. */
export default function LessonPreparingMascot({ compact = false }: { compact?: boolean }) {
  const mascot = useMascotStore((state) => state.selected);
  const Art = PREPARING_ART[mascot];
  return (
    <span
      className={`sound-preparing-mascot${compact ? " sound-preparing-mascot--compact" : ""}`}
      data-mascot={mascot}
      aria-hidden="true"
    >
      <Art />
    </span>
  );
}
