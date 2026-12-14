import { useRef, useState } from "react";
import AlertDialog from "@/components/AlertDialog";
import PressButton from "@/components/ui/PressButton";
import { stopLessonPreparation } from "@/services/easyLesson";
import { cancelReservationNotification } from "@/services/notifications";
import { useLessonPlayerStore } from "@/stores/lessonPlayer";
import { useToastStore } from "@/stores/toast";
import { AppError } from "@/services/api";
import { removeAudio } from "@/utils/audioCache";
import { clearCoverage } from "@/utils/listenCoverage";
import { useIsMounted } from "@/hooks/useIsMounted";

export default function LessonStopButton({
  lessonId,
  reservationId,
  onStopped,
}: {
  lessonId: string;
  reservationId?: string;
  onStopped: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [pending, setPending] = useState(false);
  const lock = useRef(false);
  const mounted = useIsMounted();
  const toast = useToastStore((state) => state.showToast);
  const stop = async () => {
    if (lock.current) return;
    lock.current = true;
    setPending(true);
    const player = useLessonPlayerStore.getState();
    if (player.lessonId === lessonId) player.stop();
    try {
      const result = await stopLessonPreparation(lessonId, reservationId);
      if (result.status === "deleted") {
        for (const id of result.lesson_ids ?? [lessonId]) {
          const current = useLessonPlayerStore.getState();
          if (current.lessonId === id) current.stop();
          clearCoverage(id);
          await removeAudio(id).catch(() => {});
        }
        await Promise.all(
          result.reservation_ids.map((id) => cancelReservationNotification(id).catch(() => {})),
        );
      }
      if (!mounted.current) return;
      setOpen(false);
      toast(
        result.status === "deleted"
          ? "备课已停止，课堂已删除"
          : result.status === "ready"
            ? "课堂已备好，可正常收听"
            : "课堂状态已更新",
      );
      onStopped();
    } catch (error) {
      if (mounted.current)
        toast(error instanceof AppError ? error.detail : "停止尚未完成，请稍后重试");
    } finally {
      lock.current = false;
      if (mounted.current) setPending(false);
    }
  };
  return (
    <>
      <PressButton
        className="ui-text-button sound-stop-preparation"
        disabled={pending}
        onClick={() => setOpen(true)}
      >
        {pending ? "正在停止…" : "停止备课"}
      </PressButton>
      <AlertDialog
        open={open}
        title="停止备课？"
        description="本次课堂及已生成的部分内容将被删除，无法恢复。"
        confirmText={pending ? "正在停止…" : "停止并删除"}
        cancelText="继续备课"
        pending={pending}
        onConfirm={() => void stop()}
        onCancel={() => {
          if (!pending) setOpen(false);
        }}
      />
    </>
  );
}
