/**
 * Haptic feedback wrapper (触觉反馈封装).
 *
 * Native-only: every call is a silent no-op on web/dev builds and on devices
 * without a vibrator motor. All failures are swallowed — haptics are pure
 * embellishment and must never surface an error into the learning flow.
 *
 * Call sites follow the "four-act" question choreography:
 *   select an option      -> light()      轻点, 确认"我选了"
 *   verdict: correct      -> correct()    成功振感
 *   verdict: incorrect    -> wrong()      错误振感(比 warning 更明确)
 *   streak milestone (5)  -> milestone()  中强度敲击, 庆祝连击
 */
import { Capacitor } from "@capacitor/core";
import { Haptics, ImpactStyle, NotificationType } from "@capacitor/haptics";

const supported = Capacitor.isNativePlatform();

function fire(run: () => Promise<void>) {
  if (!supported) return;
  run().catch(() => {
    // ignore — no motor, no permission, or plugin unavailable
  });
}

export const haptics = {
  light: () => fire(() => Haptics.impact({ style: ImpactStyle.Light })),
  correct: () => fire(() => Haptics.notification({ type: NotificationType.Success })),
  wrong: () => fire(() => Haptics.notification({ type: NotificationType.Error })),
  milestone: () => fire(() => Haptics.impact({ style: ImpactStyle.Medium })),
};
