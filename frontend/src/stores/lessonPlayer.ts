import { markPlaybackStarted } from "@/services/easyLesson";
/**
 * Global Easy Lesson audio player store.
 *
 * Owns the HTMLAudioElement and the streaming fetch pipeline at module level
 * so audio keeps playing after the user navigates away from the player page.
 * The player page (EasyLessonPlayer.tsx) is just a view over this store —
 * unmounting it never pauses the audio or revokes the blob URL.
 *
 * Playback only stops when:
 * - a different lesson starts (playLesson switches sessions)
 * - stop() is called explicitly (e.g. entering voice chat)
 * - notifyLessonFailed() aborts a failing generation
 *
 * 听完判定: 本 store 同时负责"播放区间覆盖率"追踪 (utils/listenCoverage.ts)。
 * timeupdate 采样真正播放过的时间轴区间 (seek 跳跃/暂停不计入), checkpoint
 * 按 lessonId 持久化到 localStorage (杀进程/退出重进可恢复); 音频完整可用
 * 且覆盖率达标 (随时长自适应 90%-95%) 时调用 POST /easy-lessons/{id}/complete
 * 幂等上报, 后端写入 listened_at 并保存学习记录。
 */

import { create } from "zustand";
import { App as CapApp } from "@capacitor/app";
import { apiFetch } from "@/services/api";
import { cancelLessonNotification } from "@/services/notifications";
import {
  getAudioCheck,
  getLessonDetail,
  getLessonTimeline,
  reportLessonCompleted,
} from "@/services/easyLesson";
import type { AudioCheckResponse, LessonDetail, TimelineBeat } from "@/services/easyLesson";
import { useToastStore } from "@/stores/toast";
import {
  getCachedAudio,
  getCachedTimeline,
  markAudioListened,
  saveTimeline,
  storeAudio,
} from "@/utils/audioCache";
import {
  addInterval,
  coveredSeconds,
  loadCoverage,
  requiredRatio,
  saveCoverage,
  type CoverageCheckpoint,
} from "@/utils/listenCoverage";

/** 每次 Range 请求拉取的字节数。
 *
 * 课堂音频为 48kHz/160kbps CBR (后端 LESSON_TTS_*), 1.25MB ≈ 65s 音频,
 * 与 3s 轮询间隔配合可保证流式播放不因拉取粒度而断续。
 */
const RANGE_CHUNK_SIZE = 1280 * 1024;
/** 流式模式下轮询间隔 (ms) */
const STREAM_POLL_INTERVAL = 3000;

interface LessonPlayerState {
  /** 当前播放会话对应的课堂，无会话时为 null */
  lessonId: string | null;
  lessonTitle: string;
  playbackEnded: boolean;
  isPlaying: boolean;
  currentTime: number;
  duration: number;
  audioLoaded: boolean;
  audioLoading: boolean;
  audioError: boolean;
  isStreaming: boolean;
  playbackRate: number;
  setPlaybackRate: (rate: number) => void;
  /**
   * 播放时间轴 (句级时间戳, 同步文稿高亮)。null = 无时间轴 (旧课堂/尚未加载),
   * 播放页回落静态文稿展示。流式生成时随 audio-check 轮询增量追加。
   */
  timeline: TimelineBeat[] | null;

  /** 开始（或恢复）某课堂的播放；已有会话直接复用。autoPlay 仅控制新会话，默认自动播放。 */
  playLesson: (lessonId: string, detail: LessonDetail, options?: { autoPlay?: boolean }) => void;
  togglePlayPause: () => Promise<void>;
  /** 暂停当前播放（不影响流式拉取，会话保留） */
  pause: () => void;
  seek: (time: number) => void;
  /** 完全停止并销毁播放会话 */
  stop: () => void;
  /** 课堂生成失败（preparing 阶段）时由播放页调用 */
  notifyLessonFailed: () => void;
}

/**
 * 播放会话。放在模块级变量而不是 store state 里，
 * 避免把 Audio 元素 / Blob URL / AbortController 放进 React 可观察状态。
 */
interface Session {
  lessonId: string;
  lessonDate: string;
  reminderCancelled: boolean;
  /** 服务端已确认听完 (detail.listened_at 非空或本次会话上报成功) */
  listened: boolean;
  abort: AbortController;
  audio: HTMLAudioElement | null;
  audioUrl: string | null;
  // 流式加载状态
  chunks: Uint8Array[];
  readOffset: number;
  // 流式生成是否已完毕（数据层面）
  streamingComplete: boolean;
  // 当前段播完后是否继续在自然间隙中拼接下一段
  streaming: boolean;
  // 用户主动暂停标记：段间拼接完成后不自动续播
  wantPause: boolean;
  // 播放时间轴 beat 累积 (与 store.timeline 镜像; 流式期间增量追加)
  timelineBeats: TimelineBeat[];
  // 时间轴同步在途标记 (轮询触发的并发 syncTimeline 去重, 防重复追加)
  timelineSyncing: boolean;
  // --- 听完判定 (播放区间覆盖率, 详见 utils/listenCoverage.ts) ---
  /** 覆盖率 checkpoint (按 lessonId 持久化到 localStorage, 跨退出恢复) */
  coverage: CoverageCheckpoint;
  /** 上次采样锚点: 音频位置(秒) + 墙钟(ms); null 表示待重新锚定 */
  covAnchor: { t: number; w: number } | null;
  /** 听完上报进行中 (防并发重复上报) */
  reportInFlight: boolean;
  /** 上次 checkpoint 落盘时间 (ms), 用于播放中节流持久化 */
  lastPersistAt: number;
}

let session: Session | null = null;

/** sleep，可被 abort 提前唤醒 */
function sleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise<void>((resolve) => {
    const timer = setTimeout(resolve, ms);
    signal.addEventListener(
      "abort",
      () => {
        clearTimeout(timer);
        resolve();
      },
      { once: true },
    );
  });
}

/** 会话是否已被替换/销毁（异步续点处用来防止旧会话写坏新状态） */
function stale(s: Session): boolean {
  return session !== s;
}

/**
 * 当前播放位置 (秒) — 供渲染层高频采样 (rAF 逐句填充动画)。
 * store 的 currentTime 只随 timeupdate (~4Hz) 更新, 填充动画需要更细的粒度,
 * 故直接读 audio 元素; 无会话/无元素时返回 null。
 */
export function getPlayerTime(): number | null {
  const a = session?.audio;
  return a ? a.currentTime : null;
}

// ---------------------------------------------------------------------------
// 播放时间轴 (同步文稿高亮): 拉取 / 增量追加 / 缓存
// ---------------------------------------------------------------------------

/** 把会话累积的 beats 镜像到 store (新数组引用触发订阅者更新)。 */
function publishTimeline(s: Session): void {
  useLessonPlayerStore.setState({
    timeline: s.timelineBeats.length > 0 ? [...s.timelineBeats] : null,
  });
}

/**
 * 从服务端同步时间轴增量 (after_beat = 当前累积数, 首次即全量)。
 * 生成完成的课堂在拿到全量后写入 IndexedDB (随音频条目同命运淘汰);
 * 任何失败静默降级 — 无时间轴只是没有高亮, 绝不影响播放。
 */
async function syncTimeline(s: Session): Promise<void> {
  if (s.timelineSyncing) return;
  s.timelineSyncing = true;
  try {
    const resp = await getLessonTimeline(s.lessonId, s.timelineBeats.length);
    if (stale(s)) return;
    if (resp.beats.length > 0) {
      s.timelineBeats.push(...resp.beats);
      publishTimeline(s);
    }
    if (resp.is_complete && s.timelineBeats.length > 0) {
      void saveTimeline(s.lessonId, s.timelineBeats);
    }
  } catch {
    // 静默: 下次轮询/进入页面会再试
  } finally {
    s.timelineSyncing = false;
  }
}

// ---------------------------------------------------------------------------
// 听完判定: 播放区间覆盖率采样 / checkpoint 持久化 / 达标上报
// ---------------------------------------------------------------------------

/** 播放中 checkpoint 落盘节流间隔 (ms) — 进程被杀时最多丢失该窗口的覆盖 */
const COVERAGE_PERSIST_INTERVAL = 5000;
/** 达标上报遇 409 (课堂状态未收敛) 时的重试参数 */
const COMPLETE_RETRY_DELAY = 10_000;
const COMPLETE_MAX_ATTEMPTS = 5;

/**
 * 采样一次覆盖区间: 锚点 → 当前位置。
 *
 * 仅当"位置增量 ≤ 墙钟增量 × playbackRate + 容差"时认定为连续播放并覆盖
 * 该区间; 位置突增 (seek 快进) 不覆盖, 位置回退 (seek 回跳) 不覆盖 ——
 * 两者都只重置锚点。暂停期间位置不前进, 天然不产生覆盖。流式段间拼接
 * 换新元素时位置衔接连续 (墙钟差只会更大), 无需特殊处理。
 */
function sampleCoverage(s: Session): void {
  if (s.coverage.reported) return;
  const audio = s.audio;
  if (!audio) return;
  const t = audio.currentTime;
  const w = Date.now();
  const anchor = s.covAnchor;
  s.covAnchor = { t, w };
  if (!anchor || !isFinite(t)) return;
  const dtPos = t - anchor.t;
  if (dtPos <= 0) return;
  const dtWall = (w - anchor.w) / 1000;
  const rate = audio.playbackRate > 0 ? audio.playbackRate : 1;
  if (dtPos > dtWall * rate + 0.75) return; // seek/快进跳跃, 不计覆盖
  addInterval(s.coverage.intervals, anchor.t, t);
}

/**
 * 判定覆盖率是否达标, 达标则幂等上报后端 (保存 listened_at 和学习记录)。
 *
 * 只在音频完整可用时判定: 流式拼接中 (s.streaming) duration 尚非最终值,
 * 播完当前段 ≠ 听完本课。409 (刚生成完、状态未收敛) 延时重试;
 * 404 (课堂已删除) 标记 reported 终止; 网络错误留给下次 flush 再试。
 */
async function maybeReportCompletion(s: Session): Promise<void> {
  if (s.coverage.reported || s.reportInFlight) return;
  const audio = s.audio;
  if (!audio || s.streaming || !isFinite(audio.duration) || audio.duration <= 0) return;
  const covered = coveredSeconds(s.coverage.intervals);
  const ratio = covered / audio.duration;
  if (ratio < requiredRatio(audio.duration)) return;

  s.reportInFlight = true;
  try {
    for (let attempt = 0; attempt < COMPLETE_MAX_ATTEMPTS; attempt++) {
      if (s.abort.signal.aborted) return;
      try {
        await reportLessonCompleted(s.lessonId, {
          covered_ratio: Math.min(1, ratio),
          covered_seconds: Math.round(covered),
          duration_seconds: Math.round(audio.duration),
        });
        s.coverage.reported = true;
        // 区间数据已完成使命, 清空只留 reported 标记 (防重复上报)
        s.coverage.intervals = [];
        saveCoverage(s.coverage);
        // 给本地缓存条目打"已听"保留标记 (任意 2xx 都代表服务端确认已听完,
        // 含幂等重报的 already=true), 之后清理缓存不再淘汰该音频
        s.listened = true;
        void markAudioListened(s.lessonId);
        console.info(
          `[lessonPlayer] 听完上报成功: lesson=${s.lessonId}, 覆盖率=${(Math.min(1, ratio) * 100).toFixed(1)}%`,
        );
        return;
      } catch (err) {
        const status = (err as { response?: { status?: number } })?.response?.status;
        if (status === 404) {
          s.coverage.reported = true;
          saveCoverage(s.coverage);
          return;
        }
        if (status === 409 && attempt < COMPLETE_MAX_ATTEMPTS - 1) {
          await sleep(COMPLETE_RETRY_DELAY, s.abort.signal);
          continue;
        }
        console.warn("[lessonPlayer] 听完上报失败, 等待下次时机重试:", err);
        return;
      }
    }
  } finally {
    s.reportInFlight = false;
  }
}

/** 采样 + 落盘 + 达标判定 (暂停/结束/切后台/销毁会话时调用)。 */
function flushCoverage(s: Session): void {
  if (s.coverage.reported) return;
  sampleCoverage(s);
  saveCoverage(s.coverage);
  s.lastPersistAt = Date.now();
  void maybeReportCompletion(s);
}

/** 当前活动会话立即落盘 (app 切后台 / 页面隐藏时由全局监听调用)。 */
function flushActiveSessionCoverage(): void {
  const s = session;
  if (s) flushCoverage(s);
}

/** 创建或更新 Audio 元素（保持播放连续性） */
function updateAudioElement(s: Session, newBlob: Blob, autoPlay: boolean): void {
  const oldAudio = s.audio;
  const wasPlaying = oldAudio && !oldAudio.paused;

  // 防御性补采: 若旧元素仍在播放中被替换, 先把最后一段覆盖记上
  if (oldAudio) sampleCoverage(s);

  // 必须显式暂停旧 Audio，否则它会继续从缓冲区播放，导致双重声音
  if (oldAudio) {
    oldAudio.pause();
  }

  // 读取精确的当前播放位置：必须在 pause() 之后（避免拿到 ~250ms 前的
  // timeupdate 旧值），且在 removeAttribute("src") + load() 之前
  // （那两步会把 currentTime 重置为 0，导致拼接后从开头重播）
  const savedTime = oldAudio ? oldAudio.currentTime : 0;

  if (oldAudio) {
    oldAudio.removeAttribute("src");
    oldAudio.load();
  }

  // 释放旧 URL
  if (s.audioUrl) URL.revokeObjectURL(s.audioUrl);

  const newUrl = URL.createObjectURL(newBlob);
  s.audioUrl = newUrl;

  const newAudio = new Audio(newUrl);
  newAudio.playbackRate = useLessonPlayerStore.getState().playbackRate;
  s.audio = newAudio;

  newAudio.addEventListener("loadedmetadata", () => {
    if (stale(s)) return;
    const targetTime = Math.min(savedTime, Math.max(0, newAudio.duration - 0.1));
    newAudio.currentTime = targetTime;
    // 元素更换后旧锚点作废, 等待下次 timeupdate 重新锚定
    s.covAnchor = null;
    useLessonPlayerStore.setState({
      duration: newAudio.duration,
      audioLoaded: true,
      audioLoading: false,
    });
    if ((autoPlay || wasPlaying) && !s.wantPause) {
      newAudio.play().then(
        () => useLessonPlayerStore.setState({ isPlaying: true }),
        () => useLessonPlayerStore.setState({ isPlaying: false }),
      );
    }
    // 完整音频就绪 (缓存/整段下载/流式最终拼接): 恢复的 checkpoint 可能
    // 已达标而未上报 (上次进程被杀), 立即补一次判定
    void maybeReportCompletion(s);
  });

  newAudio.addEventListener("playing", () => {
    if (!stale(s)) void markPlaybackStarted(s.lessonId).catch(() => {});
    if (stale(s) || s.reminderCancelled) return;
    s.reminderCancelled = true;
    void cancelLessonNotification(s.lessonId);
  });

  newAudio.addEventListener("timeupdate", () => {
    if (stale(s)) return;
    useLessonPlayerStore.setState({ currentTime: newAudio.currentTime });
    // 听完判定采样: 每次 timeupdate (~4Hz) 记覆盖, 每 5s 落盘一次 checkpoint
    if (!s.coverage.reported) {
      sampleCoverage(s);
      if (Date.now() - s.lastPersistAt >= COVERAGE_PERSIST_INTERVAL) {
        saveCoverage(s.coverage);
        s.lastPersistAt = Date.now();
        void maybeReportCompletion(s);
      }
    }
  });

  newAudio.addEventListener("ended", () => {
    if (stale(s)) return;
    // 播放到尾: 覆盖补采到 duration 并落盘 (流式模式下判定推迟到拼接完成)
    flushCoverage(s);
    // 流式模式下当前段播完进入段间拼接：audioLoading 置真，
    // 一方面播放页按钮显示缓冲态，另一方面播放入口在段间间隙保持缓冲态
    useLessonPlayerStore.setState(
      s.streaming
        ? { isPlaying: false, currentTime: newAudio.duration, audioLoading: true }
        : { isPlaying: false, currentTime: newAudio.duration, playbackEnded: true },
    );
    // 流式模式下，当前段播完后在自然间隙中加载下一段
    if (s.streaming) void handleAudioEnded(s);
  });

  newAudio.addEventListener("error", () => {
    if (stale(s)) return;
    useLessonPlayerStore.setState({ audioError: true, audioLoading: false });
    useToastStore.getState().showToast("音频加载失败");
  });
}

/**
 * 当前段播放结束（ended 事件）时调用。
 * 在段落间的自然间隙中拉取新数据并拼接，然后从断点继续播放。
 * 用户感知到的只是正常的段间停顿，不会出现重复播放。
 */
async function handleAudioEnded(s: Session): Promise<void> {
  const signal = s.abort.signal;
  // 失败时释放 ended 置位的 audioLoading，避免按钮/播放胶囊卡在加载态
  const settle = () => {
    if (!stale(s) && !signal.aborted) {
      useLessonPlayerStore.setState({ audioLoading: false });
    }
  };

  let check: AudioCheckResponse;
  try {
    // 如果还没有新数据，轮询等待（段间间隙中用户不会觉得奇怪）。
    // audioLoading 在 ended 时已置真，这里保持，直到续播或确认结束。
    check = await getAudioCheck(s.lessonId);
    if (stale(s)) return;
    while (
      check.audio_size_bytes <= s.readOffset &&
      !check.is_complete &&
      !s.streamingComplete &&
      !signal.aborted
    ) {
      await sleep(STREAM_POLL_INTERVAL, signal);
      if (stale(s) || signal.aborted) return;
      check = await getAudioCheck(s.lessonId);
      if (stale(s)) return;
    }
  } catch (err) {
    console.warn("Failed to check audio progress:", err);
    settle();
    return;
  }

  // 流式生成完毕且没有新数据
  if (check.audio_size_bytes <= s.readOffset) {
    if (check.is_complete || s.streamingComplete) {
      const fullBlob = new Blob(s.chunks as BlobPart[], { type: "audio/mpeg" });
      storeAudio(s.lessonId, s.lessonDate, fullBlob, s.listened).catch(() => {});
      // 只停止内部拉取，不切换 UI：本次会话全程保持流式播放形态
      s.streaming = false;
      // 音频至此完整可用: 用户若一路直播听到尾, 此刻补做听完判定
      // (ended 事件触发时 s.streaming 还是 true, 判定被推迟到了这里)
      void maybeReportCompletion(s);
      // 收尾对齐时间轴 (拉齐尾部 beats + 全量写缓存)
      void syncTimeline(s);
    }
    useLessonPlayerStore.setState({ audioLoading: false, playbackEnded: !s.streaming });
    return;
  }

  // 拉取新字节（一次性拉到当前可用末尾） — apiFetch 每次注入最新 token 与版本头
  const start = s.readOffset;
  const end = check.audio_size_bytes - 1;
  try {
    const resp = await apiFetch(`/easy-lessons/${s.lessonId}/audio`, {
      headers: { Range: `bytes=${start}-${end}` },
      redirect: "follow",
    });
    if (!resp.ok && resp.status !== 206) {
      settle();
      return;
    }

    const buffer = await resp.arrayBuffer();
    if (stale(s)) return;
    s.chunks.push(new Uint8Array(buffer));
    s.readOffset += buffer.byteLength;
  } catch {
    settle();
    return;
  }

  // 拼接新 blob，从 savedTime（新内容起始处）继续播放
  const blob = new Blob(s.chunks as BlobPart[], { type: "audio/mpeg" });
  updateAudioElement(s, blob, true);

  // 如果此时流式生成已完成，安排缓存
  if (check.is_complete) {
    s.streamingComplete = true;
    const fullBlob = new Blob(s.chunks as BlobPart[], { type: "audio/mpeg" });
    storeAudio(s.lessonId, s.lessonDate, fullBlob, s.listened).catch(() => {});
    // 只停止内部拉取，不切换 UI：本次会话全程保持流式播放形态
    s.streaming = false;
    // 最终段已拼接、音频完整可用: 补一次听完判定
    // (正常路径由最终段的 ended/loadedmetadata 触发, 这里兜底)
    void maybeReportCompletion(s);
    // 收尾对齐时间轴 (拉齐尾部 beats + 全量写缓存)
    void syncTimeline(s);
  }
}

/** 流式音频拉取循环 */
async function streamAudio(s: Session): Promise<void> {
  const signal = s.abort.signal;
  s.streaming = true;
  useLessonPlayerStore.setState({ isStreaming: true, audioLoading: true });
  s.chunks = [];
  s.readOffset = 0;
  s.streamingComplete = false;

  let firstChunkLoaded = false;

  try {
    while (!signal.aborted && !stale(s)) {
      // 检查音频进度
      const check = await getAudioCheck(s.lessonId);
      if (signal.aborted || stale(s)) return;

      // 时间轴增量: beat 数增长即拉取 (与音频同节奏, fire-and-forget 不阻塞拉流)
      if ((check.timeline_beats ?? 0) > s.timelineBeats.length) {
        void syncTimeline(s);
      }

      // 拉取新数据
      if (check.audio_size_bytes > s.readOffset) {
        const start = s.readOffset;
        const end = Math.min(start + RANGE_CHUNK_SIZE, check.audio_size_bytes) - 1;

        try {
          const resp = await apiFetch(`/easy-lessons/${s.lessonId}/audio`, {
            headers: { Range: `bytes=${start}-${end}` },
            redirect: "follow",
          });

          if (signal.aborted || stale(s)) return;

          if (!resp.ok && resp.status !== 206) {
            console.warn("Audio range request failed:", resp.status);
          } else {
            const buffer = await resp.arrayBuffer();
            if (signal.aborted || stale(s)) return;
            const newBytes = new Uint8Array(buffer);
            s.chunks.push(newBytes);
            s.readOffset += newBytes.byteLength;

            // 只在首个 chunk 时创建音频并开始播放，
            // 后续 chunk 由 ended 事件在段间自然间隙中拼接
            if (!firstChunkLoaded) {
              const blob = new Blob(s.chunks as BlobPart[], { type: "audio/mpeg" });
              updateAudioElement(s, blob, true);
              firstChunkLoaded = true;
            }
          }
        } catch (err) {
          if (signal.aborted || stale(s)) return;
          console.warn("Audio fetch error:", err);
        }
      }

      // 检查是否完成
      if (check.is_complete) {
        // 拉取最后可能剩余的数据（ended handler 会在播放结束时拼接）
        if (check.audio_size_bytes > s.readOffset) {
          const start = s.readOffset;
          const end = check.audio_size_bytes - 1;
          try {
            const resp = await apiFetch(`/easy-lessons/${s.lessonId}/audio`, {
              headers: { Range: `bytes=${start}-${end}` },
              redirect: "follow",
            });
            if (resp.ok || resp.status === 206) {
              const buffer = await resp.arrayBuffer();
              if (stale(s)) return;
              s.chunks.push(new Uint8Array(buffer));
              s.readOffset += buffer.byteLength;
            }
          } catch {
            // ignore final chunk fetch error
          }
        }

        s.streamingComplete = true;
        // 收尾对齐: 拉齐最后落库的 beats 并把全量时间轴写入缓存
        void syncTimeline(s);

        // 如果音频尚未创建（极端情况：流在首段播放前就完成了），直接加载
        if (!s.audio && s.chunks.length > 0) {
          const fullBlob = new Blob(s.chunks as BlobPart[], { type: "audio/mpeg" });
          updateAudioElement(s, fullBlob, true);
          storeAudio(s.lessonId, s.lessonDate, fullBlob, s.listened).catch(() => {});
          // 音频尚未创建意味着也没有 ended handler 会触发，所以直接关闭
          s.streaming = false;
        }
        // 否则：不关闭 s.streaming，让 ended handler 继续工作。
        // handleAudioEnded 会在所有段落播完后负责拼接、缓存、关闭。
        // 注意：全程不关闭 isStreaming UI 状态，本次会话保持流式形态，
        // 只有下次进入页面时才使用完整音频模式。
        return;
      }

      // 等待下一轮
      await sleep(STREAM_POLL_INTERVAL, signal);
    }
  } catch (err) {
    if (!signal.aborted && !stale(s)) {
      console.error("Stream audio error:", err);
      s.streaming = false;
      useLessonPlayerStore.setState({ audioError: true, audioLoading: false, isStreaming: false });
    }
  }
}

/** 还没有音频数据时轮询等待，直到出现首批字节再进入流式拉取 */
async function waitForFirstBytes(s: Session): Promise<void> {
  const signal = s.abort.signal;
  while (!signal.aborted && !stale(s)) {
    await sleep(STREAM_POLL_INTERVAL, signal);
    if (signal.aborted || stale(s)) return;

    try {
      const check = await getAudioCheck(s.lessonId);
      if (signal.aborted || stale(s)) return;
      if (check.audio_size_bytes > 0) {
        await streamAudio(s);
        return;
      }
      // 同时检查是否失败
      const freshDetail = await getLessonDetail(s.lessonId);
      if (signal.aborted || stale(s)) return;
      if (freshDetail.status === "failed") {
        useLessonPlayerStore.setState({ audioError: true, audioLoading: false });
        useToastStore.getState().showToast("课堂生成失败");
        return;
      }
    } catch {
      // ignore polling errors
    }
  }
}

/** 加载管道：缓存 → 完整下载 → 流式 */
async function startPlayback(s: Session, detail: LessonDetail): Promise<void> {
  try {
    // 第一步: 检查 IndexedDB 缓存（完整音频）
    const cachedBlob = await getCachedAudio(s.lessonId, detail.lesson_date);
    if (stale(s)) return;
    if (cachedBlob) {
      // 服务端已确认听完但本地条目缺标记 (他设备听完/旧版本缓存): 补打
      // "已听"保留标记, 避免下次进入轻松一课时被当作过期缓存清掉
      if (detail.listened_at) void markAudioListened(s.lessonId);
      updateAudioElement(s, cachedBlob, true);
      // 时间轴: 优先本地缓存 (重听/离线零请求), 缺失时拉服务端并补写缓存
      const cachedTimeline = await getCachedTimeline(s.lessonId, detail.lesson_date);
      if (stale(s)) return;
      if (cachedTimeline) {
        s.timelineBeats.push(...cachedTimeline);
        publishTimeline(s);
      } else {
        void syncTimeline(s);
      }
      return;
    }

    // 第二步: 如果没有缓存，判断是否需要流式加载
    if (detail.status === "ready" && detail.audio_size_bytes > 0) {
      // 完整音频，一次性下载
      useLessonPlayerStore.setState({ audioLoading: true });
      const resp = await apiFetch(`/easy-lessons/${s.lessonId}/audio`, { redirect: "follow" });
      if (stale(s)) return;
      if (!resp.ok) throw new Error(`Audio fetch failed: ${resp.status}`);
      const blob = await resp.blob();
      // 已听完的课堂 (听过列表重听/他设备听完): 下载时原子写入"已听"保留标记
      storeAudio(s.lessonId, detail.lesson_date, blob, detail.listened_at != null).catch(() => {});
      if (stale(s)) return;
      updateAudioElement(s, blob, true);
      // 时间轴随音频一起缓存 (saveTimeline 经写入链排在 storeAudio 之后)
      void syncTimeline(s);
    } else if (detail.audio_size_bytes > 0 || detail.sections_finalized > 0) {
      // 流式加载
      await streamAudio(s);
    } else {
      // 还没有音频，等待流式
      useLessonPlayerStore.setState({ audioLoading: true, isStreaming: true });
      s.streaming = true;
      await waitForFirstBytes(s);
    }
  } catch (err) {
    if (!stale(s) && !s.abort.signal.aborted) {
      console.error("Failed to load lesson audio:", err);
      useToastStore.getState().showToast("音频加载失败");
      useLessonPlayerStore.setState({ audioError: true, audioLoading: false });
    }
  }
}

/** 销毁当前会话：中止拉取、暂停并释放音频资源 */
function teardownSession(): void {
  const s = session;
  if (!s) return;
  session = null;
  // 销毁前把听完覆盖率采样落盘 (切课堂/显式 stop 不丢已播进度)
  if (!s.coverage.reported) {
    sampleCoverage(s);
    saveCoverage(s.coverage);
  }
  s.abort.abort();
  if (s.audio) {
    s.audio.pause();
    s.audio.removeAttribute("src");
    s.audio.load();
    s.audio = null;
  }
  if (s.audioUrl) {
    URL.revokeObjectURL(s.audioUrl);
    s.audioUrl = null;
  }
}

export const useLessonPlayerStore = create<LessonPlayerState>((set, get) => ({
  lessonId: null,
  lessonTitle: "",
  playbackEnded: false,
  isPlaying: false,
  currentTime: 0,
  duration: 0,
  audioLoaded: false,
  audioLoading: false,
  audioError: false,
  isStreaming: false,
  timeline: null,
  playbackRate: 1,
  setPlaybackRate: (rate) => {
    if (![0.75, 1, 1.25, 1.5, 2].includes(rate)) return;
    if (session?.audio) {
      sampleCoverage(session);
      session.audio.playbackRate = rate;
      session.covAnchor = null;
    }
    set({ playbackRate: rate });
  },

  playLesson: (lessonId, detail, options) => {
    const lessonTitle = detail.kp_titles?.length ? detail.kp_titles.join("、") : detail.kp_title;
    // 同一课堂已有活动会话（例如退出播放页后再进来）：直接复用，
    // 音频从当前位置继续。出错过的会话允许重试。
    // 但会话已停滞（音频播完且不在缓冲中——段间拼接失败或自然播完）时，
    // 沿用旧版行为重新加载（缓存/整段下载），恢复可播状态。
    const a = session?.audio;
    const stalled = !!a && a.ended && !get().audioLoading;
    if (session && session.lessonId === lessonId && !get().audioError && !stalled) {
      set({ lessonTitle });
      return;
    }
    teardownSession();
    const s: Session = {
      lessonId,
      lessonDate: detail.lesson_date,
      reminderCancelled: false,
      listened: detail.listened_at != null,
      abort: new AbortController(),
      audio: null,
      audioUrl: null,
      chunks: [],
      readOffset: 0,
      streamingComplete: false,
      streaming: false,
      wantPause: options?.autoPlay === false,
      // 恢复该课堂的听完覆盖率 checkpoint (跨退出 app / 杀进程继续累计)
      coverage: loadCoverage(lessonId),
      covAnchor: null,
      reportInFlight: false,
      lastPersistAt: Date.now(),
      timelineBeats: [],
      timelineSyncing: false,
    };
    session = s;
    set({
      lessonId,
      lessonTitle,
      playbackEnded: false,
      isPlaying: false,
      currentTime: 0,
      duration: 0,
      audioLoaded: false,
      audioLoading: false,
      audioError: false,
      isStreaming: false,
      timeline: null,
    });
    void startPlayback(s, detail);
  },

  togglePlayPause: async () => {
    const s = session;
    if (!s?.audio) return;
    if (get().isPlaying) {
      get().pause();
    } else {
      s.wantPause = false;
      try {
        await s.audio.play();
        if (stale(s)) return;
        if (s.wantPause) {
          s.audio.pause();
          return;
        }
        set({ isPlaying: true, playbackEnded: false });
      } catch {
        if (!stale(s)) useToastStore.getState().showToast("播放失败");
      }
    }
  },

  pause: () => {
    const s = session;
    if (!s) return;
    s.wantPause = true;
    if (s.audio && !s.audio.paused) {
      flushCoverage(s);
      s.audio.pause();
    }
    set({ isPlaying: false, audioLoading: false });
  },

  seek: (time) => {
    const s = session;
    if (!s || !s.audio) return;
    // 跳转前把已播部分采样入账, 然后作废锚点 —
    // 跳过的区间不计覆盖 (下次 timeupdate 重新锚定)
    sampleCoverage(s);
    s.audio.currentTime = time;
    s.covAnchor = null;
    set({ currentTime: time, playbackEnded: false });
  },

  stop: () => {
    teardownSession();
    set({
      lessonId: null,
      lessonTitle: "",
      playbackEnded: false,
      isPlaying: false,
      currentTime: 0,
      duration: 0,
      audioLoaded: false,
      audioLoading: false,
      audioError: false,
      isStreaming: false,
      timeline: null,
    });
  },

  notifyLessonFailed: () => {
    const s = session;
    if (s) {
      // 停止流式拉取，避免无限轮询一个已失败的课堂
      s.streaming = false;
      s.abort.abort();
    }
    set({ audioError: true, audioLoading: false, isStreaming: false });
  },
}));

// ---------------------------------------------------------------------------
// 全局生命周期: 切后台/页面隐藏时立即落盘听完覆盖率并补判定,
// 防止 Android 杀进程丢失 checkpoint。模块级注册一次, 与播放会话共存亡。
// ---------------------------------------------------------------------------

if (typeof document !== "undefined") {
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) flushActiveSessionCoverage();
  });
  window.addEventListener("pagehide", flushActiveSessionCoverage);
}
// 原生 appStateChange 在 Android WebView 上比 visibilitychange 更可靠
void CapApp.addListener("appStateChange", ({ isActive }) => {
  if (!isActive) flushActiveSessionCoverage();
}).catch(() => {
  // web 端插件不可用时忽略 (已由上面的 document 监听覆盖)
});
