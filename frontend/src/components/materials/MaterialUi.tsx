import type { ButtonHTMLAttributes, ReactNode } from "react";
import PressButton from "@/components/ui/PressButton";
import UIIcon from "@/components/ui/UIIcon";

export function SourceIcon({ type }: { type: string }) {
  return (
    <span className={`material-file-icon material-file-icon--${type}`} aria-hidden="true">
      {type === "web" ? (
        <UIIcon name="link" />
      ) : (
        <>
          <UIIcon name="file" width="24" height="28" />
          <small>
            {({ pdf: "PDF", docx: "DOC", xlsx: "XLS", txt: "TXT" } as Record<string, string>)[
              type
            ] ?? "FILE"}
          </small>
        </>
      )}
    </span>
  );
}
export function MaterialButton({
  children,
  secondary = false,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & { secondary?: boolean }) {
  return (
    <PressButton
      {...props}
      className={`material-button ${secondary ? "secondary" : "primary"} ${props.className ?? ""}`}
    >
      {children}
    </PressButton>
  );
}
export function TextButton({ children, ...props }: ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <PressButton {...props} className={`material-text-button ${props.className ?? ""}`}>
      {children}
    </PressButton>
  );
}
export function IconButton({
  icon,
  label,
  ...props
}: Omit<ButtonHTMLAttributes<HTMLButtonElement>, "children"> & {
  icon: Parameters<typeof UIIcon>[0]["name"];
  label: string;
}) {
  return (
    <PressButton
      {...props}
      className={`material-icon-button ${props.className ?? ""}`}
      aria-label={label}
    >
      <UIIcon name={icon} width="19" height="19" />
    </PressButton>
  );
}
export function Notice({ children, warning = false }: { children: ReactNode; warning?: boolean }) {
  return (
    <div className={`material-notice ${warning ? "warning" : ""}`}>
      <UIIcon name={warning ? "warning" : "book"} width="17" height="17" />
      <div>{children}</div>
    </div>
  );
}
export function SourceTable({ cells }: { cells: string[][] }) {
  if (!cells.length) return null;
  return (
    <div
      className="material-table-scroll"
      data-swipe-ignore
      tabIndex={0}
      aria-label="资料表格，可横向滚动"
    >
      <table>
        <thead>
          <tr>
            {cells[0]?.map((cell, i) => (
              <th key={i}>{cell || "　"}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {cells.slice(1).map((row, i) => (
            <tr key={i}>
              {row.map((cell, j) => (
                <td key={j}>{cell || "　"}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
