/** 三种形象共用尺寸和交互外壳；未指定形象时使用本机设置。 */
import type { FC } from "react";
import { useMascotStore } from "@/stores/mascot";
import type { MascotId } from "@/types/mascot";
import FoldArt from "./mascots/FoldArt";
import GlyphArt from "./mascots/GlyphArt";
import HollowArt from "./mascots/HollowArt";

interface MascotArtProps {
  variant?: MascotId;
}

const ART = { fold: FoldArt, glyph: GlyphArt, hollow: HollowArt };

const MascotArt: FC<MascotArtProps> = ({ variant }) => {
  const selected = useMascotStore((state) => state.selected);
  const Art = ART[variant ?? selected];
  return <Art />;
};

export default MascotArt;
