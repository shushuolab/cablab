import type { ButtonHTMLAttributes } from "react";
import { usePressFeedback } from "@/hooks/usePressFeedback";

/** 复用 WebView 的按压反馈，滑动取消不会误触或留下按下状态。 */
export default function PressButton({
  onClick,
  type = "button",
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement>) {
  const press = usePressFeedback();
  return (
    <button
      {...props}
      {...press.props}
      type={type}
      onClick={(event) => {
        if (press.shouldCancel(event)) {
          event.preventDefault();
          return;
        }
        onClick?.(event);
      }}
    />
  );
}
