import type { ReactNode } from "react";
import UIIcon from "./UIIcon";

export default function StateView({
  title,
  message,
  action,
  error = false,
}: {
  title: string;
  message?: string;
  action?: ReactNode;
  error?: boolean;
}) {
  return (
    <div className="ui-state" role={error ? "alert" : "status"}>
      <span className="ui-state-symbol">
        <UIIcon name={error ? "warning" : "book"} width="28" height="28" />
      </span>
      <h2>{title}</h2>
      {message && <p>{message}</p>}
      {action}
    </div>
  );
}
