import { useEffect, useRef, useState } from "react";
import { App as CapApp } from "@capacitor/app";
import { Capacitor } from "@capacitor/core";
import { LocalNotifications } from "@capacitor/local-notifications";
import {
  ensureExactNotificationPermission,
  ensureNotificationPermission,
  hasExactNotificationPermission,
  syncReservationNotifications,
} from "@/services/notifications";
import { useToastStore } from "@/stores/toast";
import "@/styles/lesson-reminder.css";

/** 为现有预约保留授权入口; 从系统设置返回时补排精确提醒。 */
export default function LessonReminderPermission({
  alwaysVisible = false,
}: {
  alwaysVisible?: boolean;
}) {
  const [allowed, setAllowed] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const enabling = useRef(false);
  const showToast = useToastStore((s) => s.showToast);
  const android = Capacitor.getPlatform() === "android";

  useEffect(() => {
    if (!android) return;
    let cancelled = false;
    const refresh = async (resync: boolean) => {
      const granted =
        (await hasExactNotificationPermission()) &&
        (await LocalNotifications.checkPermissions()).display === "granted";
      if (cancelled) return;
      setAllowed(granted);
      if (granted && resync) void syncReservationNotifications();
    };
    void refresh(false).catch(() => {
      if (!cancelled) setAllowed(false);
    });
    const listener = CapApp.addListener("appStateChange", ({ isActive }) => {
      if (isActive)
        void refresh(true).catch(() => {
          if (!cancelled) setAllowed(false);
        });
    });
    return () => {
      cancelled = true;
      void listener.then((handle) => handle.remove());
    };
  }, [android]);

  const enable = async () => {
    if (enabling.current) return;
    enabling.current = true;
    setBusy(true);
    try {
      if (!(await ensureNotificationPermission())) {
        showToast("请在系统设置中允许通知");
        return;
      }
      const granted = await ensureExactNotificationPermission();
      setAllowed(granted);
      if (granted) {
        await syncReservationNotifications();
        showToast("已开启到点提醒");
      } else {
        showToast("未开启到点提醒，可稍后重试");
      }
    } catch {
      showToast("提醒暂未开启，可稍后重试");
    } finally {
      setBusy(false);
      enabling.current = false;
    }
  };

  if (!android || (!alwaysVisible && allowed !== false)) return null;
  return (
    <div className={`lesson-reminder-permission${alwaysVisible ? " sound-reminder-status" : ""}`}>
      <svg
        width="18"
        height="18"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.7"
        aria-hidden="true"
      >
        <path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9M10 21h4" />
      </svg>
      <span>{allowed ? "到点提醒已开启" : "未开启到点提醒，不影响备课"}</span>
      <button
        type="button"
        className="lesson-reminder-enable"
        disabled={busy || allowed === true || allowed === null}
        onClick={enable}
        aria-label="开启预定课堂到点提醒"
      >
        {busy ? "开启中…" : allowed === null ? "检查中…" : allowed ? "已开启" : "开启提醒"}
      </button>
    </div>
  );
}
