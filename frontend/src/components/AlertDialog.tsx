import PressButton from "@/components/ui/PressButton";
import { createPortal } from "react-dom";

import { useId, useRef, type FC, type ReactNode } from "react";
import { useModalNavigation } from "@/hooks/useModalNavigation";

interface AlertDialogProps {
  open: boolean;
  title: string;
  description?: ReactNode;
  confirmText: string;
  cancelText?: string;
  onConfirm: () => void;
  onCancel?: () => void;
  variant?: "danger" | "primary";
  /** 附加到遮罩层的类名（如在弹层之上显示时提升 z-index） */
  className?: string;
  pending?: boolean;
  confirmDisabled?: boolean;
}

const AlertDialog: FC<AlertDialogProps> = ({
  open,
  title,
  description,
  confirmText,
  cancelText,
  onConfirm,
  onCancel,
  variant = "danger",
  className,
  pending = false,
  confirmDisabled = false,
}) => {
  const id = useId();
  const panel = useRef<HTMLDivElement>(null);
  useModalNavigation(
    panel,
    open,
    pending ? undefined : (onCancel ?? (variant === "primary" ? onConfirm : undefined)),
  );
  if (!open) return null;

  // Portal 到 body：避免被挂载点祖先的样式（如 .home > * 的 position/z-index
  // 覆盖）破坏 fixed 全屏遮罩，也逃离任何祖先层叠上下文。
  return createPortal(
    <div className={className ? `alert-dialog-backdrop ${className}` : "alert-dialog-backdrop"}>
      <div
        ref={panel}
        className="alert-dialog-card"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby={id}
        tabIndex={-1}
      >
        <div id={id} className="alert-dialog-title">
          {title}
        </div>
        {description && <div className="alert-dialog-desc">{description}</div>}
        <div className="alert-dialog-actions">
          {onCancel && (
            <PressButton
              type="button"
              className="btn-secondary alert-dialog-btn"
              onClick={onCancel}
              disabled={pending}
            >
              {cancelText || "取消"}
            </PressButton>
          )}
          <PressButton
            type="button"
            className={`btn-primary alert-dialog-btn ${variant}`}
            disabled={pending || confirmDisabled}
            onClick={onConfirm}
          >
            {confirmText}
          </PressButton>
        </div>
      </div>
    </div>,
    document.body,
  );
};

export default AlertDialog;
