import { useEffect } from "react";
import { useToastStore } from "@/stores/toast";

export default function Toast() {
  const { message, visible, hideToast } = useToastStore();

  useEffect(() => {
    if (!visible) return;
    // Longer messages need more reading time (e.g. backend validation errors)
    const duration = Math.min(6000, 2500 + (message?.length ?? 0) * 80);
    const timer = setTimeout(() => {
      hideToast();
    }, duration);
    return () => clearTimeout(timer);
  }, [visible, message, hideToast]);

  return (
    <div className={`toast-container ${visible ? "toast-visible" : "toast-hidden"}`}>
      <div className="toast-content">
        <span className="toast-message">{message}</span>
      </div>
    </div>
  );
}
