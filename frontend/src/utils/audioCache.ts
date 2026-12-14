/**
 * 课堂本地缓存：音频、时间轴、完整动画信息和已下载的图片/遮罩共用一条记录。
 * 沿用原音频规则：非当天且未听完的课堂清理；已听课堂按原排序共用500MB上限。
 * DB及store名称、版本保持兼容，不清空已有音频。缓存失败不阻断播放。
 */
import type { TimelineBeat } from "@/services/easyLesson";
import type { LessonVisualResponse } from "@/services/lessonVisual";

const DB_NAME = "easy-lesson-audio";
const STORE_NAME = "audio";
const DB_VERSION = 1;
const LISTENED_CACHE_MAX_BYTES = 500 * 1024 * 1024;

interface AudioCacheEntry {
  lessonId: string;
  lessonDate: string;
  blob?: Blob;
  cachedAt: number;
  listened?: boolean;
  listenedAt?: number;
  timeline?: TimelineBeat[] | null;
  visual?: LessonVisualResponse;
  visualAssets?: Record<string, Blob>;
}

let connection: Promise<IDBDatabase> | null = null;
let writeChain: Promise<void> = Promise.resolve();

function enqueueWrite(task: () => Promise<void>): Promise<void> {
  writeChain = writeChain.then(task).catch((err) => {
    console.warn("[audioCache] queued write failed:", err);
  });
  return writeChain;
}

function openDB(): Promise<IDBDatabase> {
  if (connection) return connection;
  connection = new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, DB_VERSION);
    request.onerror = () => {
      connection = null;
      reject(request.error ?? new Error("Failed to open lesson cache DB"));
    };
    request.onsuccess = () => {
      const db = request.result;
      db.onversionchange = () => {
        db.close();
        connection = null;
      };
      db.onclose = () => {
        connection = null;
      };
      resolve(db);
    };
    request.onupgradeneeded = () => {
      const db = request.result;
      if (!db.objectStoreNames.contains(STORE_NAME)) {
        const store = db.createObjectStore(STORE_NAME, { keyPath: "lessonId" });
        store.createIndex("lessonDate", "lessonDate", { unique: false });
      }
    };
  });
  // 不允许/不支持IndexedDB时可能同步抛错；下次使用仍可重试。
  connection = connection.catch((error) => {
    connection = null;
    throw error;
  });
  return connection;
}

async function readEntry(lessonId: string): Promise<AudioCacheEntry | null> {
  try {
    const db = await openDB();
    return await new Promise((resolve, reject) => {
      const request = db.transaction(STORE_NAME, "readonly").objectStore(STORE_NAME).get(lessonId);
      request.onsuccess = () => resolve(request.result ?? null);
      request.onerror = () => reject(request.error);
    });
  } catch (err) {
    console.warn("[audioCache] read failed:", err);
    return null;
  }
}

/** 所有内容共用串行读改写，避免同时下载的音频/图片互相覆盖；等待事务真正提交。 */
function updateEntry(
  lessonId: string,
  change: (entry: AudioCacheEntry | undefined) => AudioCacheEntry | undefined,
): Promise<void> {
  return enqueueWrite(async () => {
    const db = await openDB();
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, "readwrite");
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
      tx.onabort = () => reject(tx.error ?? new Error("Lesson cache write aborted"));
      const store = tx.objectStore(STORE_NAME);
      const request = store.get(lessonId);
      request.onsuccess = () => {
        try {
          const entry = change(request.result);
          if (entry) store.put(entry);
        } catch (error) {
          tx.abort();
          reject(error);
        }
      };
    });
  });
}

export async function getCachedAudio(lessonId: string, lessonDate: string): Promise<Blob | null> {
  const entry = await readEntry(lessonId);
  return entry?.lessonDate === lessonDate ? (entry.blob ?? null) : null;
}

export function storeAudio(
  lessonId: string,
  lessonDate: string,
  blob: Blob,
  listened = false,
): Promise<void> {
  return updateEntry(lessonId, (stored) => {
    const existing = stored?.lessonDate === lessonDate ? stored : undefined;
    return {
      ...existing,
      lessonId,
      lessonDate,
      blob,
      cachedAt: Date.now(),
      listened: listened || existing?.listened || undefined,
      listenedAt: existing?.listenedAt ?? (listened ? Date.now() : undefined),
      timeline: existing?.timeline ?? null,
    };
  });
}

export async function getCachedTimeline(
  lessonId: string,
  lessonDate: string,
): Promise<TimelineBeat[] | null> {
  const entry = await readEntry(lessonId);
  return entry?.lessonDate === lessonDate && entry.timeline?.length ? entry.timeline : null;
}

export function saveTimeline(lessonId: string, timeline: TimelineBeat[]): Promise<void> {
  return updateEntry(lessonId, (entry) => (entry ? { ...entry, timeline } : undefined));
}

export function markAudioListened(lessonId: string): Promise<void> {
  return updateEntry(lessonId, (entry) =>
    entry && !entry.listened ? { ...entry, listened: true, listenedAt: Date.now() } : undefined,
  );
}

export async function getCachedVisual(
  lessonId: string,
  lessonDate: string,
): Promise<LessonVisualResponse | null> {
  const entry = await readEntry(lessonId);
  return entry?.lessonDate === lessonDate && entry.visual?.status === "ready" ? entry.visual : null;
}

/** 只保存最终动画；音频尚在下载时也可创建课堂条目，之后音频合并写入。 */
export function storeVisual(
  lessonId: string,
  lessonDate: string,
  visual: LessonVisualResponse,
  listened = false,
): Promise<void> {
  if (visual.status !== "ready" || !visual.manifest?.scenes.length) return Promise.resolve();
  const paths = new Set(
    visual.manifest.scenes.flatMap((scene) => [
      scene.image_url,
      ...scene.parts.map((p) => p.mask_url),
      ...scene.parts.flatMap((p) => (p.image_url ? [p.image_url] : [])),
    ]),
  );
  return updateEntry(lessonId, (stored) => {
    const existing = stored?.lessonDate === lessonDate ? stored : undefined;
    return {
      ...existing,
      lessonId,
      lessonDate,
      cachedAt: existing?.cachedAt ?? Date.now(),
      listened: listened || existing?.listened || undefined,
      listenedAt: existing?.listenedAt ?? (listened ? Date.now() : undefined),
      visual,
      visualAssets: Object.fromEntries(
        Object.entries(existing?.visualAssets ?? {}).filter(([path]) => paths.has(path)),
      ),
    };
  });
}

export async function getCachedVisualAsset(lessonId: string, path: string): Promise<Blob | null> {
  return (await readEntry(lessonId))?.visualAssets?.[path] ?? null;
}

export function storeVisualAsset(lessonId: string, path: string, blob: Blob): Promise<void> {
  return updateEntry(lessonId, (entry) => {
    if (!entry?.visual?.manifest) return undefined;
    if (
      !entry.visual.manifest.scenes.some(
        (s) =>
          s.image_url === path || s.parts.some((p) => p.mask_url === path || p.image_url === path),
      )
    )
      return undefined;
    return { ...entry, visualAssets: { ...entry.visualAssets, [path]: blob } };
  });
}

/** 重做图解时只失效图解部分；原音频、时间轴和已听标记继续保留。 */
export function clearCachedVisual(lessonId: string): Promise<void> {
  return updateEntry(lessonId, (entry) =>
    entry ? { ...entry, visual: undefined, visualAssets: undefined } : undefined,
  );
}

export function clearStaleAudio(todayDate: string): Promise<void> {
  return enqueueWrite(async () => {
    const db = await openDB();
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, "readwrite");
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
      tx.onabort = () => reject(tx.error);
      const store = tx.objectStore(STORE_NAME);
      let totalBytes = 0;
      const listenedEntries: { key: string; sortTime: number; size: number }[] = [];
      const request = store.openCursor();
      request.onsuccess = () => {
        const cursor = request.result;
        if (!cursor) {
          listenedEntries.sort((a, b) => a.sortTime - b.sortTime);
          for (const entry of listenedEntries) {
            if (totalBytes <= LISTENED_CACHE_MAX_BYTES) break;
            store.delete(entry.key);
            totalBytes -= entry.size;
          }
          return;
        }
        const entry = cursor.value as AudioCacheEntry;
        if (entry.lessonDate !== todayDate && !entry.listened) {
          cursor.delete();
        } else {
          const size =
            (entry.blob?.size ?? 0) +
            Object.values(entry.visualAssets ?? {}).reduce((sum, blob) => sum + blob.size, 0) +
            (entry.visual ? new Blob([JSON.stringify(entry.visual)]).size : 0);
          totalBytes += size;
          if (entry.listened)
            listenedEntries.push({
              key: entry.lessonId,
              sortTime: entry.listenedAt ?? entry.cachedAt,
              size,
            });
        }
        cursor.continue();
      };
    });
  });
}

/** 删除课堂时整条删除，音频、动画和图片共用同一清理入口。 */
export function removeAudio(lessonId: string): Promise<void> {
  return enqueueWrite(async () => {
    const db = await openDB();
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, "readwrite");
      tx.objectStore(STORE_NAME).delete(lessonId);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
      tx.onabort = () => reject(tx.error);
    });
  });
}
