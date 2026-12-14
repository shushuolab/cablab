import { useCallback, useEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import zhihuLogo from "@/assets/zhihu.svg";
import { TabBrandRow, TabPageHeading } from "@/components/TabPageHeader";
import PageLoading from "@/components/PageLoading";
import ResourceSearchingState from "@/components/resources/ResourceSearchingState";
import Spinner from "@/components/Spinner";
import PressButton from "@/components/ui/PressButton";
import StateView from "@/components/ui/StateView";
import { useCachedRefresh } from "@/hooks/useCachedRefresh";
import { useAuthStore } from "@/stores/auth";
import { useToastStore } from "@/stores/toast";
import { formatResourceTime } from "@/utils/timeFormat";
import { mergeResourceItems } from "@/utils/resourceFeed";
import {
  getResourceCover,
  getResources,
  openResource,
  type ResourceFeed,
  type ResourceItem,
} from "@/services/resources";

function ResourceCover({ item }: { item: ResourceItem }) {
  const container = useRef<HTMLDivElement>(null);
  const [image, setImage] = useState<string | null>(null);
  useEffect(() => {
    if (item.source === "zhihu" || !item.icon_available || !container.current) return;
    const controller = new AbortController();
    let objectUrl: string | null = null;
    const observer = new IntersectionObserver(
      ([entry]) => {
        if (!entry?.isIntersecting) return;
        observer.disconnect();
        void getResourceCover(item.id, controller.signal)
          .then((blob) => {
            if (controller.signal.aborted) return;
            objectUrl = URL.createObjectURL(blob);
            setImage(objectUrl);
          })
          .catch(() => {});
      },
      { rootMargin: "300px" },
    );
    observer.observe(container.current);
    return () => {
      controller.abort();
      observer.disconnect();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [item.id, item.source, item.icon_available, item.cover_version]);
  return (
    <div className="resource-cover" ref={container} aria-hidden="true">
      {item.source === "zhihu" ? (
        <img className="resource-zhihu-logo" src={zhihuLogo} alt="" />
      ) : image ? (
        <img src={image} alt="" onError={() => setImage(null)} />
      ) : (
        <span className="resource-cover-placeholder">
          {(item.site_host || new URL(item.url).hostname)
            .replace(/^www\./, "")
            .slice(0, 1)
            .toUpperCase()}
        </span>
      )}
    </div>
  );
}

export default function Resources() {
  const scope = useAuthStore((state) => state.user?.id ?? "anonymous");
  return <ResourceList key={scope} scope={scope} />;
}

function ResourceList({ scope }: { scope: string }) {
  const location = useLocation();
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const update = () => {
      if (document.visibilityState === "visible") setNow(Date.now());
    };
    const timer = window.setInterval(update, 60_000);
    document.addEventListener("visibilitychange", update);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", update);
    };
  }, []);
  const { data, loading, error, refresh } = useCachedRefresh<ResourceFeed>(
    { namespace: "resources", version: 5, scope, fetcher: getResources },
    [location.key],
  );
  const [visible, setVisible] = useState<{
    source: ResourceFeed | null;
    items: ResourceItem[];
    next: string | null;
  }>({
    source: null,
    items: [],
    next: null,
  });
  const [loadingMore, setLoadingMore] = useState(false);
  const [paginationError, setPaginationError] = useState<ResourceFeed | null>(null);
  const sentinel = useRef<HTMLDivElement>(null);
  const opening = useRef(false);
  const paging = useRef(false);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  // 采集期间更新首屏快照，新资料按内容时间进入列表。
  useEffect(() => {
    if (!data?.collecting) return;
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") void refresh();
    }, 8000);
    return () => window.clearInterval(timer);
  }, [data?.collecting, refresh]);
  // 新快照覆盖旧数据，保留已加载的条目，并按相同的内容时间规则归并。
  if (data && data !== visible.source) {
    setVisible({
      source: data,
      items: mergeResourceItems(data.items, visible.items),
      next: data.next_cursor,
    });
  }
  const items = visible.items;
  const cursor = visible.next;
  const moreFailed = paginationError !== null && paginationError === visible.source;
  const loadMore = useCallback(async () => {
    if (!cursor || paging.current) return;
    paging.current = true;
    setLoadingMore(true);
    setPaginationError(null);
    try {
      const known = new Set(items.map((item) => item.id));
      const received: ResourceItem[] = [];
      let next: string | null = cursor;
      do {
        const page = await getResources(next);
        if (!alive.current) return;
        received.push(...page.items);
        if (page.next_cursor === next) throw new Error("分页游标未推进");
        next = page.next_cursor;
        // 首屏刷新会重置游标，自动越过已加载的页，继续补充新内容。
        if (page.items.some((item) => !known.has(item.id))) break;
      } while (next);
      setVisible((previous) =>
        previous.source !== visible.source
          ? previous
          : {
              ...previous,
              items: mergeResourceItems(previous.source?.items ?? [], received, previous.items),
              next,
            },
      );
    } catch {
      if (alive.current) setPaginationError(visible.source);
    } finally {
      paging.current = false;
      if (alive.current) setLoadingMore(false);
    }
  }, [cursor, items, visible.source]);
  useEffect(() => {
    const node = sentinel.current;
    if (!node || !cursor || loadingMore) return;
    const resume = () => {
      const bounds = node.getBoundingClientRect();
      if (
        document.visibilityState === "visible" &&
        bounds.top <= innerHeight + 240 &&
        bounds.bottom >= 0
      ) {
        void loadMore();
      }
    };
    // 失败后暂停自动请求，保留当前游标；恢复网络或轻触重试后继续。
    const observer = moreFailed
      ? null
      : new IntersectionObserver(
          (entries) => {
            if (
              document.visibilityState === "visible" &&
              entries.some((entry) => entry.isIntersecting)
            ) {
              void loadMore();
            }
          },
          { rootMargin: "0px 0px 240px 0px" },
        );
    observer?.observe(node);
    window.addEventListener("online", resume);
    document.addEventListener("visibilitychange", resume);
    return () => {
      observer?.disconnect();
      window.removeEventListener("online", resume);
      document.removeEventListener("visibilitychange", resume);
    };
  }, [cursor, loadingMore, loadMore, moreFailed]);
  const open = async (item: ResourceItem) => {
    if (opening.current) return;
    opening.current = true;
    try {
      await openResource(item);
    } catch {
      useToastStore.getState().showToast("暂时无法打开，请稍后重试");
    } finally {
      opening.current = false;
    }
  };
  return (
    <div className="page resources-page">
      <TabBrandRow />
      <TabPageHeading title="发现" subtitle="围绕学习目标，拓展阅读" />
      {loading && !data ? (
        <PageLoading message="正在加载资料…" />
      ) : !data ? (
        <StateView
          error
          title="暂时无法加载"
          message="请检查网络后重试"
          action={
            <PressButton className="btn-primary" onClick={() => void refresh()}>
              重新加载
            </PressButton>
          }
        />
      ) : items.length === 0 ? (
        data.collecting ? (
          <ResourceSearchingState />
        ) : (
          <StateView
            title="还没有相关资料"
            message={
              data.has_goals
                ? "相关资料准备好后会出现在这里。"
                : "创建学习目标后，在这里发现值得看的资料。"
            }
          />
        )
      ) : (
        <>
          {error && <p className="resource-refresh-error">暂时无法更新，当前显示上次内容</p>}
          <div className="resource-list">
            {items.map((item) => {
              const contentTime = formatResourceTime(item.content_at, now);
              return (
                <PressButton
                  key={item.id}
                  className="resource-item"
                  onClick={() => void open(item)}
                  aria-label={[item.title, contentTime, "查看原文"].filter(Boolean).join("，")}
                >
                  <div className="resource-copy">
                    <h2>{item.title}</h2>
                    <div className="resource-meta">
                      <span className="resource-meta-source">
                        <span>
                          {item.site_name ||
                            (item.source === "zhihu"
                              ? "知乎"
                              : item.site_host || new URL(item.url).hostname)}
                        </span>
                        {item.publisher && (
                          <>
                            <span className="resource-meta-dot" aria-hidden="true" />
                            <span>{item.publisher}</span>
                          </>
                        )}
                      </span>
                      {contentTime && (
                        <time dateTime={item.content_at ?? undefined}>{contentTime}</time>
                      )}
                    </div>
                  </div>
                  <ResourceCover
                    key={`${item.id}:${item.cover_version ?? "none"}:${item.icon_available ?? false}`}
                    item={item}
                  />
                </PressButton>
              );
            })}
          </div>
          <div
            ref={sentinel}
            className="resource-footer"
            role="status"
            aria-live="polite"
            aria-busy={loadingMore}
            aria-label={loadingMore ? "正在加载资料" : undefined}
          >
            {loadingMore ? (
              <Spinner size="sm" />
            ) : moreFailed ? (
              <PressButton className="resource-retry" onClick={() => void loadMore()}>
                加载失败，轻触重试
              </PressButton>
            ) : !cursor && !data.collecting ? (
              <p className="resource-end">已经到底了</p>
            ) : null}
          </div>
        </>
      )}
    </div>
  );
}
