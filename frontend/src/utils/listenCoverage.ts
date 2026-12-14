/**
 * 听完判定 — 播放区间覆盖率追踪与本地 checkpoint 持久化。
 *
 * 原理: 只有"实际播放过"的时间轴区间才计入覆盖率 (由 lessonPlayer.ts 在
 * timeupdate 采样, 带墙钟一致性校验), 因此:
 * - 反复重听同一段不会虚增 (区间并集)
 * - 拖动进度条跳过的部分不计入 (位置突增被拒绝)
 * - 暂停期间不计入 (位置不前进)
 *
 * 覆盖率 = 已播区间并集长度 / 音频总时长, 达到 requiredRatio(duration)
 * 即视为"听完", 由 lessonPlayer 调用后端 /complete 幂等上报。
 *
 * checkpoint 按 lessonId 存 localStorage: 杀进程 / 退出 app 后重进可恢复
 * 继续累计; 上报成功后标记 reported, 不再重复上报。7 天未更新的条目在
 * 写入时惰性清理。
 */

export interface CoverageCheckpoint {
  lessonId: string;
  /** 已播放的时间轴区间(秒), 有序且互不重叠 */
  intervals: [number, number][];
  /** 是否已成功上报"听完" (防重复上报/重复学习记录) */
  reported: boolean;
  /** 最后更新时间 (ms), 用于清理过期条目 */
  updatedAt: number;
}

const KEY_PREFIX = "lesson_coverage:";
const CLEANUP_MARKER_KEY = "lesson_coverage:last_cleanup";
/** 超过 7 天未更新的 checkpoint 视为过期 (课堂按日生成, 足够宽裕) */
const STALE_MS = 7 * 24 * 60 * 60 * 1000;
/** 清理扫描最短间隔 (1 天一次) */
const CLEANUP_INTERVAL_MS = 24 * 60 * 60 * 1000;

/** 读取某课堂的覆盖率 checkpoint; 无记录/数据损坏时返回全新对象。 */
export function loadCoverage(lessonId: string): CoverageCheckpoint {
  try {
    const raw = localStorage.getItem(KEY_PREFIX + lessonId);
    if (raw) {
      const parsed = JSON.parse(raw) as Partial<CoverageCheckpoint>;
      if (parsed && Array.isArray(parsed.intervals)) {
        return {
          lessonId,
          intervals: parsed.intervals.filter(
            (iv): iv is [number, number] => Array.isArray(iv) && iv.length === 2,
          ),
          reported: parsed.reported === true,
          updatedAt: typeof parsed.updatedAt === "number" ? parsed.updatedAt : Date.now(),
        };
      }
    }
  } catch {
    // 数据损坏按全新处理
  }
  return { lessonId, intervals: [], reported: false, updatedAt: Date.now() };
}

/** 持久化 checkpoint (尽力而为: 存储不可用时静默放弃, 不影响播放)。 */
export function saveCoverage(cp: CoverageCheckpoint): void {
  cp.updatedAt = Date.now();
  try {
    localStorage.setItem(KEY_PREFIX + cp.lessonId, JSON.stringify(cp));
    cleanupStaleCoverage();
  } catch {
    // ignore
  }
}

export function clearCoverage(lessonId: string): void {
  try {
    localStorage.removeItem(KEY_PREFIX + lessonId);
  } catch {
    // ignore
  }
}

/** 惰性清理过期 checkpoint, 至多一天扫描一次。 */
function cleanupStaleCoverage(): void {
  try {
    const last = Number(localStorage.getItem(CLEANUP_MARKER_KEY) || 0);
    const now = Date.now();
    if (now - last < CLEANUP_INTERVAL_MS) return;
    localStorage.setItem(CLEANUP_MARKER_KEY, String(now));
    const expired: string[] = [];
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i);
      if (!key || !key.startsWith(KEY_PREFIX) || key === CLEANUP_MARKER_KEY) continue;
      const raw = localStorage.getItem(key);
      if (!raw) continue;
      const parsed = JSON.parse(raw) as { updatedAt?: number };
      if (typeof parsed.updatedAt === "number" && now - parsed.updatedAt > STALE_MS) {
        expired.push(key);
      }
    }
    expired.forEach((key) => localStorage.removeItem(key));
  } catch {
    // ignore
  }
}

/**
 * 把一段新播放的区间并入覆盖集合 (原地合并, 保持有序不重叠)。
 * 区间数量通常极少 (连续播放合并为一段), 排序合并成本可忽略。
 */
export function addInterval(intervals: [number, number][], start: number, end: number): void {
  if (!(end > start) || !isFinite(start) || !isFinite(end)) return;
  intervals.push([start, end]);
  intervals.sort((a, b) => a[0] - b[0]);
  const merged: [number, number][] = [];
  for (const [s, e] of intervals) {
    const last = merged[merged.length - 1];
    if (last && s <= last[1]) {
      if (e > last[1]) last[1] = e;
    } else {
      merged.push([s, e]);
    }
  }
  intervals.length = 0;
  intervals.push(...merged);
}

/** 覆盖区间的总长度 (秒)。 */
export function coveredSeconds(intervals: [number, number][]): number {
  return intervals.reduce((sum, [s, e]) => sum + Math.max(0, e - s), 0);
}

/**
 * 听完所需覆盖率阈值 — 随音频总时长自适应:
 * ≤5 分钟需 95%, 之后每分钟降 0.5 个百分点, ≥15 分钟封顶 90%。
 * (实时课约 15 分钟, 预约课 5-30 分钟; 音频越长, 允许的跳过余量越大)
 */
export function requiredRatio(durationSeconds: number): number {
  const minutes = durationSeconds / 60;
  const ratio = 0.95 - (minutes - 5) * 0.005;
  return Math.min(0.95, Math.max(0.9, ratio));
}
