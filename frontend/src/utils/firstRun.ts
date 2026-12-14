/**
 * Generic first-run (first-use-after-install) tracking.
 *
 * Device-scoped: records live in localStorage outside the `cablab_cache:`
 * prefix, so they survive login/logout and are only cleared when the app is
 * uninstalled (which wipes localStorage) — exactly matching "安装后首次"
 * semantics. Use this whenever you need to know whether a page is opened or
 * a feature is used for the first time since install.
 *
 * Also supports "first N runs" semantics: entries can carry a run count
 * (see `getRunCount` / `markRunIncrement`), so a hint can be shown for the
 * first N uses instead of only the very first one.
 *
 * Key naming convention:
 *   - pages:    "page:<route>"     e.g. "page:scenes"
 *   - features: "feature:<name>"   e.g. "feature:voice_chat"
 *
 * All records are stored under a single versioned localStorage key as a map
 * of `key -> entry`, where an entry is either a plain first-run timestamp
 * (legacy format, written by `markRun`, counts as 1 run) or an object
 * `{ t: first-run timestamp, n: run count }` (written by `markRunIncrement`).
 */

const STORAGE_KEY = "cablab_first_run_v1";

/** Legacy entry: plain first-run timestamp. Current entry: timestamp + run count. */
type FirstRunEntry = number | { t: number; n: number };

type FirstRunRecord = Record<string, FirstRunEntry>;

interface RunInfo {
  /** First-run timestamp (ms). */
  t: number;
  /** Total run count. */
  n: number;
}

/** Normalize a stored entry; `null` means "never marked" (or corrupt). */
function normalize(entry: FirstRunEntry | undefined): RunInfo | null {
  if (entry === undefined) return null;
  if (typeof entry === "number") return { t: entry, n: 1 };
  if (entry && typeof entry.t === "number" && typeof entry.n === "number") {
    return { t: entry.t, n: entry.n };
  }
  return null;
}

// Shared fallback and notifications keep every consumer on the same first-run truth.
let memoryRecord: FirstRunRecord = {};
let memoryOnly = false;
const listeners = new Set<() => void>();

function notifyRunsChanged(): void {
  for (const listener of listeners) listener();
}

export function subscribeFirstRun(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

function readRecord(): FirstRunRecord {
  if (memoryOnly) return memoryRecord;
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    const parsed = raw ? JSON.parse(raw) : null;
    memoryRecord = parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
  } catch {
    memoryOnly = true;
  }
  return memoryRecord;
}

function writeRecord(record: FirstRunRecord): boolean {
  memoryRecord = record;
  let persisted = false;
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(record));
    memoryOnly = false;
    persisted = true;
  } catch {
    memoryOnly = true;
  }
  notifyRunsChanged();
  return persisted;
}

if (typeof window !== "undefined") {
  window.addEventListener("storage", (event) => {
    if (event.key === STORAGE_KEY || event.key === null) {
      memoryOnly = false;
      notifyRunsChanged();
    }
  });
}

/**
 * Whether `key` has never been marked as run.
 * When storage is unavailable, an unmarked key is first-run and subsequent
 * marks remain available in memory for this app session.
 */
export function isFirstRun(key: string): boolean {
  return normalize(readRecord()[key]) === null;
}

/** Record that `key` has now been run. Idempotent; keeps the first timestamp. */
export function markRun(key: string): void {
  markRuns([key]);
}

/** Batch marking shares the same timestamps and storage; reports durable persistence. */
export function markRuns(keys: readonly string[]): boolean {
  const record = readRecord();
  let changed = false;
  for (const key of keys) {
    if (normalize(record[key]) !== null) continue;
    record[key] = Date.now();
    changed = true;
  }
  return changed ? writeRecord(record) : !memoryOnly;
}

/**
 * How many times `key` has been marked via `markRunIncrement` (a legacy
 * timestamp-only marker counts as 1). Returns 0 when absent or on storage
 * read errors before any in-memory marks (callers comparing `count < n` will show content).
 */
export function getRunCount(key: string): number {
  return normalize(readRecord()[key])?.n ?? 0;
}

/**
 * Record one run of `key`, incrementing its run count (preserving the first
 * timestamp). Returns the new count. Use for "show during the first N runs"
 * semantics; plain once-ever markers should keep using `markRun`.
 */
export function markRunIncrement(key: string): number {
  const record = readRecord();
  const info = normalize(record[key]);
  const next: RunInfo = { t: info?.t ?? Date.now(), n: (info?.n ?? 0) + 1 };
  record[key] = next;
  writeRecord(record);
  return next.n;
}

/** Timestamp (ms) when `key` was first marked as run, or `null` if never. */
export function getFirstRunAt(key: string): number | null {
  return normalize(readRecord()[key])?.t ?? null;
}

/**
 * Remove markers whose key starts with `prefix` and were recorded before
 * `cutoffTs`. Keeps per-entity marker families (e.g. one marker per lesson)
 * from growing unbounded. Writes only when something was pruned.
 */
export function pruneRunsBefore(prefix: string, cutoffTs: number): void {
  const record = readRecord();
  let changed = false;
  for (const key of Object.keys(record)) {
    const info = normalize(record[key]);
    if (key.startsWith(prefix) && info !== null && info.t < cutoffTs) {
      delete record[key];
      changed = true;
    }
  }
  if (changed) writeRecord(record);
}

/** Clear the marker for `key` so it counts as first-run again (debugging/re-show). */
export function resetRun(key: string): void {
  resetRuns([key]);
}

/** Reset a feature family without clearing unrelated first-run/count records. */
export function resetRuns(keys: readonly string[]): void {
  const record = readRecord();
  let changed = false;
  for (const key of keys) {
    if (!Object.hasOwn(record, key)) continue;
    delete record[key];
    changed = true;
  }
  if (changed) writeRecord(record);
}

/** Clear all first-run markers (debugging only). */
export function resetAllRuns(): void {
  memoryRecord = {};
  try {
    localStorage.removeItem(STORAGE_KEY);
    memoryOnly = false;
  } catch {
    memoryOnly = true;
  }
  notifyRunsChanged();
}
