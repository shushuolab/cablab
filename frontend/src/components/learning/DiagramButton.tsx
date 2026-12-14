import type { ButtonHTMLAttributes } from "react";
import { usePressFeedback } from "@/hooks/usePressFeedback";

/** 图解的触摸反馈随滚动取消；键盘焦点保留。 */
export default function DiagramButton({
  onClick,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement>) {
  const press = usePressFeedback();
  return (
    <button
      {...props}
      {...press.props}
      type="button"
      onClick={(event) => {
        if (!press.shouldCancel(event)) onClick?.(event);
      }}
    />
  );
}
