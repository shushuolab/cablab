/**
 * Agent web 工具活动轮询 — 思考气泡旁的状态文案。
 *
 * 对话回合进行中 (active=true) 以 ~1.2s 间隔轮询 agent-activity 端点,
 * 把"当前正在执行的 web 工具"映射为用户文案:
 * - web_search → 正在查资料
 * - web_fetch  → 正在分析网页内容
 * - ai_notes   → 正在记录关键信息 (备注检查点轮整轮登记, 覆盖模型思考时间)
 *
 * 后端 AgentRunner 串行执行工具, 任一时刻至多一种活动 → 天然只展示一种文案。
 * 回合结束 (active=false) 时: 渲染期立即返回 null (防旧值闪现), effect 清理
 * 阶段重置状态并停止轮询; 单次轮询失败静默保留上一次值 (装饰性状态, 不打断
 * 对话)。fetcher 经 ref 取最新闭包 (独立 effect 同步), 调用方可以内联箭头
 * 函数而不会导致轮询反复拆建。
 */

import { useEffect, useRef, useState } from "react";

const POLL_INTERVAL_MS = 1200;

/** 工具名 → 用户可见文案 (后端保持英文枚举, 前端映射中文, 仓库惯例) */
const ACTIVITY_TEXT: Record<string, string> = {
  web_search: "正在查资料",
  web_fetch: "正在分析网页内容",
  ai_notes: "正在记录关键信息",
  card_writing: "正在整理要点",
  card_editing: "正在更新知识卡",
};

export function useAgentActivityText(
  fetcher: (() => Promise<string | null>) | null,
  active: boolean,
): string | null {
  const [activity, setActivity] = useState<string | null>(null);

  // 最新 fetcher 闭包 (每次渲染后同步, 声明在轮询 effect 之前保证首拍可用)
  const fetcherRef = useRef(fetcher);
  useEffect(() => {
    fetcherRef.current = fetcher;
  });

  const inFlightRef = useRef(false);

  useEffect(() => {
    if (!active) return;
    let cancelled = false;
    const tick = async () => {
      const fn = fetcherRef.current;
      if (!fn || inFlightRef.current) return;
      inFlightRef.current = true;
      try {
        const value = await fn();
        if (!cancelled) setActivity(value);
      } catch {
        // 网络抖动/偶发失败: 保留上一次值, 下一拍重试
      } finally {
        inFlightRef.current = false;
      }
    };
    void tick();
    const timer = window.setInterval(() => void tick(), POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
      setActivity(null);
    };
  }, [active]);

  // active=false 的当次渲染早于 effect 清理, 用派生守卫防旧值闪现
  if (!active || !activity) return null;
  return ACTIVITY_TEXT[activity] ?? null;
}
