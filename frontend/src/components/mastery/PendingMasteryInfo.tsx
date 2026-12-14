import { useState } from "react";
import AlertDialog from "@/components/AlertDialog";
import PressButton from "@/components/ui/PressButton";

export default function PendingMasteryInfo() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <PressButton
        className="ms-pending-info"
        aria-label="查看掌握度为 0% 的说明"
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
      >
        <svg
          viewBox="0 0 16 16"
          width="12"
          height="12"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.3"
          aria-hidden="true"
        >
          <circle cx="8" cy="8" r="6" />
          <path d="M8 4.5v4" />
          <circle cx="8" cy="11" r=".65" fill="currentColor" stroke="none" />
        </svg>
      </PressButton>
      <AlertDialog
        className="alert-dialog-above-sheet"
        open={open}
        title="掌握度说明"
        description="已学习，尚无有效测验结果，暂显示为 0%。请在学习后的次日，不看提示独立答题，更新掌握度。"
        confirmText="知道了"
        variant="primary"
        onConfirm={() => setOpen(false)}
      />
    </>
  );
}
