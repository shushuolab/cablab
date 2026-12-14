import { useEffect, useState } from "react";
import type { FC } from "react";
import Spinner from "@/components/Spinner";

interface LoadingOverlayProps {
  /** Rotating status messages (cycles every `intervalMs`); omit for a spinner-only overlay */
  messages?: string[];
  /** Secondary hint line rendered under the message */
  hint?: string;
  /** true = fixed full-screen veil (wizard generation steps); false = absolute veil inside the nearest positioned ancestor */
  fullscreen?: boolean;
  intervalMs?: number;
}

const LoadingOverlay: FC<LoadingOverlayProps> = ({
  messages,
  hint,
  fullscreen = false,
  intervalMs = 2000,
}) => {
  const [index, setIndex] = useState(0);

  useEffect(() => {
    if (!messages || messages.length <= 1) return;

    const timer = setInterval(() => {
      setIndex((prev) => (prev + 1) % messages.length);
    }, intervalMs);

    return () => clearInterval(timer);
  }, [messages, intervalMs]);

  return (
    <div
      className={`loading-overlay${fullscreen ? " loading-overlay--fullscreen" : ""}`}
      role="status"
      aria-live="polite"
    >
      <div className="loading-overlay-content">
        <span className="page-loading-symbol">
          <Spinner />
        </span>
        {messages && messages.length > 0 && (
          <p className="loading-overlay-text">{messages[index]}</p>
        )}
        {hint && <p className="loading-overlay-hint">{hint}</p>}
      </div>
    </div>
  );
};

export default LoadingOverlay;
