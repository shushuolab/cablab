/** Horizontal intent must win over vertical reading and small accidental movements. */
export function swipeDestination(
  page: number,
  count: number,
  dx: number,
  dy: number,
  elapsedMs: number,
  width: number,
): number {
  const distance = Math.abs(dx);
  const horizontal = distance > Math.abs(dy) * 1.25;
  const committed = distance >= Math.min(64, width * 0.2);
  const flick = distance >= 24 && distance / Math.max(elapsedMs, 1) > 0.45;
  if (!horizontal || (!committed && !flick)) return page;
  return Math.max(0, Math.min(count - 1, page + (dx < 0 ? 1 : -1)));
}
