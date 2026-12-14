/**
 * Low-level localStorage cache primitives.
 *
 * All app caches share the `cablab_cache:` prefix so they can be cleared
 * in one pass on logout. Each key is scoped to a namespace (page/feature)
 * and a user scope (JWT token, available synchronously at startup).
 */

export const CACHE_INVALIDATED_EVENT = "cablab-cache-invalidated";
let cacheGeneration = 0;
export const getCacheGeneration = (): number => cacheGeneration;

const CACHE_PREFIX = "cablab_cache:";

interface CacheEnvelope<T> {
  version: number;
  scope: string;
  timestamp: number;
  data: T;
}

function buildCacheKey(namespace: string, scope: string): string {
  return `${CACHE_PREFIX}${namespace}:${scope}`;
}

function isSameLocalDay(timestamp: number): boolean {
  const written = new Date(timestamp);
  const now = new Date();
  return (
    written.getFullYear() === now.getFullYear() &&
    written.getMonth() === now.getMonth() &&
    written.getDate() === now.getDate()
  );
}

export interface ReadCacheOptions {
  /**
   * When true, entries written before the current local calendar day are
   * treated as a cache miss — for payloads containing day-scoped data
   * (e.g. today's answer counts) that must not survive midnight.
   */
  sameLocalDay?: boolean;
}

export function readCache<T>(
  namespace: string,
  scope: string,
  version: number,
  options?: ReadCacheOptions,
): T | null {
  try {
    const raw = localStorage.getItem(buildCacheKey(namespace, scope));
    if (!raw) return null;
    const parsed = JSON.parse(raw) as CacheEnvelope<T>;
    if (parsed.version !== version) return null;
    if (parsed.scope !== scope) return null;
    if (options?.sameLocalDay && !isSameLocalDay(parsed.timestamp)) return null;
    return parsed.data;
  } catch {
    return null;
  }
}

export function writeCache<T>(namespace: string, scope: string, version: number, data: T): void {
  try {
    const payload: CacheEnvelope<T> = {
      version,
      scope,
      timestamp: Date.now(),
      data,
    };
    localStorage.setItem(buildCacheKey(namespace, scope), JSON.stringify(payload));
  } catch {
    // Ignore storage quota / private mode errors.
  }
}

/**
 * Remove entries of one namespace older than `maxAgeDays` (corrupted entries
 * go too). For per-entity namespaces (e.g. one cached session summary per
 * sessionId) that would otherwise grow without bound.
 */
export function pruneCacheNamespace(namespace: string, maxAgeDays: number): void {
  try {
    const prefix = `${CACHE_PREFIX}${namespace}:`;
    const cutoff = Date.now() - maxAgeDays * 24 * 60 * 60 * 1000;
    const keysToRemove: string[] = [];
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i);
      if (!key?.startsWith(prefix)) continue;
      try {
        const parsed = JSON.parse(localStorage.getItem(key) ?? "") as CacheEnvelope<unknown>;
        if (typeof parsed.timestamp !== "number" || parsed.timestamp < cutoff) {
          keysToRemove.push(key);
        }
      } catch {
        keysToRemove.push(key);
      }
    }
    keysToRemove.forEach((key) => localStorage.removeItem(key));
  } catch {
    // Ignore.
  }
}

export function clearAllAppCaches(): void {
  cacheGeneration += 1;
  window.dispatchEvent(new Event(CACHE_INVALIDATED_EVENT));
  try {
    const keysToRemove: string[] = [];
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i);
      if (key?.startsWith(CACHE_PREFIX) || key?.startsWith("question_draft:")) {
        keysToRemove.push(key);
      }
    }
    keysToRemove.forEach((key) => localStorage.removeItem(key));
  } catch {
    // Ignore.
  }
}
