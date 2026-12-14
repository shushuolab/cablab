import { useEffect, useRef, useState } from "react";
import * as materials from "@/services/learningMaterials";
import type { MaterialReference } from "@/components/common/chatAttachmentContext";
import { createUuid } from "@/utils/uuid";
import { readGoalMemory, writeGoalMemory } from "@/utils/goalConversationMemory";

export interface MaterialRevisionJob {
  id: string;
  reference: MaterialReference;
  message: string;
  revision?: number;
  status: "generating" | "ready" | "failed";
  background?: boolean;
  error?: string;
  retryNew?: boolean;
}
export interface MaterialRevisionPreview {
  turn: materials.MaterialTurn;
  detail: materials.MaterialDetail;
}

/** One persisted request identity survives slow responses, navigation and retries. */
export function useMaterialRevision(path: string | null, storageKey: string) {
  const [job, setJob] = useState(() =>
    readGoalMemory<MaterialRevisionJob | null>(storageKey, null),
  );
  const [preview, setPreview] = useState<MaterialRevisionPreview | null>(null);
  const current = useRef(job);
  const alive = useRef(true);
  const flight = useRef(false);
  function update(next: MaterialRevisionJob | null) {
    if (!alive.current) return;
    current.current = next;
    writeGoalMemory(storageKey, next);
    setJob(next);
  }
  function failed(request: MaterialRevisionJob, error: string, retryNew = false) {
    if (current.current?.id === request.id)
      update({ ...current.current, status: "failed", error, retryNew });
  }
  async function receive(
    request: MaterialRevisionJob,
    turn: materials.MaterialTurn,
    detail?: materials.MaterialDetail,
    open = false,
  ) {
    if (!alive.current || current.current?.id !== request.id) return;
    if (turn.status === "accepted") {
      update(null);
      return;
    }
    if (turn.status === "failed") {
      failed(request, turn.response || "这次修订未完成，可以重试。");
      return;
    }
    if (turn.status === "generating") {
      update({ ...current.current, status: "generating", error: undefined });
      return;
    }
    update({ ...current.current, status: "ready", error: undefined });
    if (open || !current.current?.background) {
      const original = detail ?? (await materials.detail(path!, request.reference.materialId));
      if (alive.current && current.current?.id === request.id)
        setPreview({ turn, detail: original });
    }
  }
  async function inspect(request: MaterialRevisionJob, open = false) {
    const turn = await materials.suggestion(path!, request.reference.materialId, request.id);
    await receive(request, turn, undefined, open);
    return turn;
  }
  async function submit(request: MaterialRevisionJob) {
    if (!path || flight.current) return;
    flight.current = true;
    update(request);
    try {
      const detail = await materials.detail(path, request.reference.materialId);
      const prepared = {
        ...request,
        background: current.current?.background,
        revision: request.revision ?? detail.revision,
      };
      update(prepared);
      const turn = await materials.chat(
        path,
        { ...detail, revision: prepared.revision },
        request.message,
        request.reference.blockIds,
        request.id,
      );
      await receive(prepared, turn, detail);
    } catch (error) {
      // A response can be lost after the server committed the request. Read the
      // same turn before permitting another POST; never silently generate twice.
      try {
        await inspect(request);
      } catch (recoveryError) {
        const status = (recoveryError as { status?: number }).status;
        const conflict = (error as { status?: number }).status === 409;
        failed(
          request,
          status === 404
            ? await materials.errorMessage(error)
            : "暂时无法获取修订进度，请重试。你的要求已保留。",
          status === 404 && conflict,
        );
      }
    } finally {
      flight.current = false;
    }
  }
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  useEffect(() => {
    if (!path || job?.status !== "generating") return;
    const check = async () => {
      if (flight.current || !current.current) return;
      flight.current = true;
      const request = current.current;
      try {
        await inspect(request);
      } catch {
        failed(request, "暂时无法获取修订进度，请重试。你的要求已保留。");
      } finally {
        flight.current = false;
      }
    };
    const first = setTimeout(() => void check(), 0);
    const timer = setInterval(() => void check(), 2000);
    return () => {
      clearTimeout(first);
      clearInterval(timer);
    };
    // Current request data lives in the ref; status changes only start/stop polling.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, job?.id, job?.status]);
  return {
    job,
    preview,
    busy: job?.status === "generating" && !job.background,
    start(reference: MaterialReference, message: string) {
      if (!path || flight.current || current.current?.status === "generating") return false;
      setPreview(null);
      void submit({ id: createUuid(), reference, message, status: "generating" });
      return true;
    },
    background() {
      if (current.current) update({ ...current.current, background: true });
    },
    closePreview() {
      setPreview(null);
    },
    clear() {
      if (current.current?.status === "generating") return;
      update(null);
      setPreview(null);
    },
    async open() {
      if (!path || !current.current || flight.current) return;
      flight.current = true;
      const request = current.current;
      try {
        await inspect(request, true);
      } catch (error) {
        failed(request, await materials.errorMessage(error));
      } finally {
        flight.current = false;
      }
    },
    async retry() {
      if (!path || !current.current || flight.current) return;
      const request = current.current;
      flight.current = true;
      let next: MaterialRevisionJob | null = null;
      try {
        if (request.retryNew) next = { ...request, id: createUuid(), revision: undefined };
        else {
          const turn = await inspect(request, true);
          if (turn.status === "failed")
            next = { ...request, id: createUuid(), revision: undefined };
        }
      } catch (error) {
        if ((error as { status?: number }).status === 404) next = request;
        else failed(request, "暂时无法获取修订进度，请重试。你的要求已保留。");
      } finally {
        flight.current = false;
      }
      if (next)
        void submit({
          ...next,
          status: "generating",
          background: false,
          error: undefined,
          retryNew: false,
        });
    },
  };
}
