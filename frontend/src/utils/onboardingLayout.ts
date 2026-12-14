export interface GuideViewport {
  left: number;
  top: number;
  width: number;
  height: number;
}
export interface GuideTarget {
  left: number;
  top: number;
  width: number;
  height: number;
  bottom: number;
}
/** Prefer free space beside the control; cap long copy instead of obscuring the control. */
export function guidePlacement(
  target: GuideTarget,
  measuredHeight: number,
  view: GuideViewport,
  preferredWidth = 336,
) {
  const width = Math.max(0, Math.min(preferredWidth, view.width - 32));
  const topEdge = view.top + 12;
  const bottomEdge = view.top + view.height - 12;
  const above = target.top - topEdge - 12;
  const below = bottomEdge - target.bottom - 12;
  const side = above >= measuredHeight || above > below ? "above" : "below";
  const maxHeight = Math.max(44, Math.min(view.height - 24, Math.max(above, below)));
  const height = Math.min(measuredHeight, maxHeight);
  const idealTop = side === "above" ? target.top - height - 12 : target.bottom + 12;
  const top = Math.max(topEdge, Math.min(idealTop, bottomEdge - height));
  const left = Math.max(
    view.left + 16,
    Math.min(target.left + target.width / 2 - width / 2, view.left + view.width - width - 16),
  );
  const arrowX = Math.max(left + 24, Math.min(target.left + target.width / 2, left + width - 24));
  return { top, left, width, maxHeight, side, arrowX, height };
}
