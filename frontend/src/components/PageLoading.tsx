import type { FC } from "react";
import Spinner from "@/components/Spinner";

interface PageLoadingProps {
  /** Primary status text; defaults to 加载中... */
  message?: string;
  /** Secondary hint line rendered under the message */
  hint?: string;
  /** true = vertically centered in a 60vh area (full-page waits); false = compact 200px block */
  tall?: boolean;
}

/**
 * Non-overlay page placeholder: spinner + message, used while a page fetches
 * its initial data. Styles live in common.css ("Loading primitives" section).
 */
const PageLoading: FC<PageLoadingProps> = ({ message = "加载中...", hint, tall = false }) => (
  <div
    className={`page-loading${tall ? " page-loading--tall" : ""}`}
    role="status"
    aria-live="polite"
  >
    <span className="page-loading-symbol">
      <Spinner />
    </span>
    <p className="page-loading-text">{message}</p>
    {hint && <p className="page-loading-hint">{hint}</p>}
  </div>
);

export default PageLoading;
