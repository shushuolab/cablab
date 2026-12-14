/**
 * Generic "render from localStorage cache immediately, then refresh in background"
 * hook. Used by pages that should feel instant on re-entry.
 */

import { useCallback, useEffect, useState, type DependencyList } from "react";
import {
  CACHE_INVALIDATED_EVENT,
  getCacheGeneration,
  readCache,
  writeCache,
} from "@/utils/localCache";

export interface UseCachedRefreshOptions<T> {
  namespace: string;
  version: number;
  scope: string;
  fetcher: () => Promise<T>;
  /**
   * Treat cache entries written before the current local calendar day as a
   * miss — for payloads with day-scoped data (today's stats) that must not
   * survive midnight.
   */
  sameLocalDay?: boolean;
  /** 需要隐藏过期预测的页面，即使有缓存也应报告刷新失败。 */
  reportRefreshError?: boolean;
}

export interface UseCachedRefreshResult<T> {
  data: T | null;
  loading: boolean;
  error: boolean;
  refresh: () => Promise<void>;
}

const inFlight = new Map<string, Promise<unknown>>();

async function fetchCached<T>(
  namespace: string,
  scope: string,
  version: number,
  fetcher: () => Promise<T>,
): Promise<T | null> {
  const generation = getCacheGeneration();
  const dedupKey = `${namespace}:${scope}:${generation}`;
  const existing = inFlight.get(dedupKey) as Promise<T | null> | undefined;
  if (existing) return existing;

  const promise = (async (): Promise<T | null> => {
    try {
      const data = await fetcher();
      if (generation !== getCacheGeneration()) return null;
      writeCache(namespace, scope, version, data);
      return data;
    } catch {
      return null;
    } finally {
      inFlight.delete(dedupKey);
    }
  })();

  inFlight.set(dedupKey, promise as Promise<unknown>);
  return promise;
}

export function useCachedRefresh<T>(
  {
    namespace,
    version,
    scope,
    fetcher,
    sameLocalDay,
    reportRefreshError,
  }: UseCachedRefreshOptions<T>,
  deps: DependencyList = [],
): UseCachedRefreshResult<T> {
  const [generation, setGeneration] = useState(getCacheGeneration);
  const readOptions = { sameLocalDay };
  const [data, setData] = useState<T | null>(() =>
    readCache<T>(namespace, scope, version, readOptions),
  );
  const [loading, setLoading] = useState(
    () => !readCache<T>(namespace, scope, version, readOptions),
  );
  const [error, setError] = useState(false);
  useEffect(() => {
    const invalidate = () => {
      setData(null);
      setLoading(true);
      setGeneration(getCacheGeneration());
    };
    window.addEventListener(CACHE_INVALIDATED_EVENT, invalidate);
    return () => window.removeEventListener(CACHE_INVALIDATED_EVENT, invalidate);
  }, []);

  // Use a string key so we don't have to spread the deps array into the
  // effect dependency list (which would make exhaustive-deps noisy).
  const depsKey = JSON.stringify(deps);

  const refresh = useCallback(async () => {
    const startedGeneration = getCacheGeneration();
    setError(false);
    const fresh = await fetchCached<T>(namespace, scope, version, fetcher);
    if (startedGeneration !== getCacheGeneration()) return;
    if (fresh !== null) {
      setData(fresh);
    } else {
      setError(true);
    }
    setLoading(false);
  }, [namespace, scope, version, fetcher]);

  useEffect(() => {
    let mounted = true;

    async function run() {
      const cached = readCache<T>(namespace, scope, version, { sameLocalDay });
      if (cached && mounted) {
        setData(cached);
        setLoading(false);
      }

      const fresh = await fetchCached<T>(namespace, scope, version, fetcher);
      if (!mounted || generation !== getCacheGeneration()) return;
      if (fresh !== null) {
        setData(fresh);
        setError(false);
      } else if (!cached || reportRefreshError) {
        setError(true);
      }
      setLoading(false);
    }

    void run();
    return () => {
      mounted = false;
    };
  }, [namespace, scope, version, fetcher, sameLocalDay, reportRefreshError, depsKey, generation]);

  return { data, loading, error, refresh };
}
