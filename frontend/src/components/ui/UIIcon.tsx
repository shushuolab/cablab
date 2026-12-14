import type { SVGProps } from "react";

type IconName =
  | "back"
  | "next"
  | "arrow"
  | "plus"
  | "more"
  | "close"
  | "check"
  | "swap"
  | "book"
  | "compass"
  | "link"
  | "chat"
  | "code"
  | "calendar"
  | "home"
  | "bars"
  | "grid"
  | "user"
  | "file"
  | "captions"
  | "microphone"
  | "clock"
  | "trash"
  | "target"
  | "flag"
  | "help"
  | "cap"
  | "warning"
  | "play"
  | "headphones"
  | "pen"
  | "sparkles"
  | "settings";
const paths: Record<IconName, string> = {
  microphone: "M9 5a3 3 0 0 1 6 0v7a3 3 0 0 1-6 0Zm-3 6v1a6 6 0 0 0 12 0v-1m-6 7v4m-4 0h8",
  captions: "M3 5h18v14H3ZM6 10h3m3 0h6M6 14h6m3 0h3",
  headphones: "M4 14v-3a8 8 0 0 1 16 0v3M4 12H3v8h4v-8Zm16 0h1v8h-4v-8Z",
  pen: "m4 15 10-10 5 5L9 20l-6 1Zm10-10 2-2 5 5-2 2M5 15l4 4M20 1v2m3 2h-2",
  sparkles: "m12 3 2.5 6.5L21 12l-6.5 2.5L12 21l-2.5-6.5L3 12l6.5-2.5ZM20 2v4m-2-2h4",
  settings:
    "M9 4 10 2h4l1 2 2 1 2-.2 2 3.4-1.2 1.8v2l1.2 1.8-2 3.4-2-.2-2 1-1 2h-4l-1-2-2-1-2 .2-2-3.4L4.2 12v-2L3 8.2l2-3.4L7 5Zm6 7a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z",
  play: "m8 4 12 8-12 8Z",
  file: "M14 2H5v20h14V7Zm0 0v5h5M8 12h8M8 16h6",
  clock: "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM12 7v5l3 2",
  trash: "M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7",
  target: "M20 12a8 8 0 1 1-8-8m4 8a4 4 0 1 1-4-4m0 4 9-9m-1 5 1-5-5 1",
  flag: "M5 21V4m0 1c5-5 9 5 14 0v10c-5 5-9-5-14 0",
  help: "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Zm-11.5-3a2.5 2.5 0 0 1 5 .5c0 1.5-2.5 2-2.5 3.5m0 3h.01",
  cap: "m2 8 10-5 10 5-10 5Zm4 2v7c4 3 8 3 12 0v-7m4-2v9",
  warning: "M12 3 2 21h20ZM12 9v5m0 3h.01",
  home: "m3 10 9-7 9 7v11h-6v-7H9v7H3Z",
  bars: "M4 21V11h4v10Zm6 0V6h4v15Zm6 0V2h4v19Z",
  grid: "M3 3h7v7H3Zm11 0h7v7h-7ZM3 14h7v7H3Zm11 0h7v7h-7Z",
  user: "M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM4 21v-2a8 8 0 0 1 16 0v2Z",
  back: "m15 18-6-6 6-6",
  next: "m9 6 6 6-6 6",
  arrow: "M4 12h16m-6-6 6 6-6 6",
  plus: "M12 5v14M5 12h14",
  more: "M5 12h.01M12 12h.01M19 12h.01",
  close: "m6 6 12 12M6 18 18 6",
  check: "m5 12 4 4L19 6",
  swap: "M4 7h16m-4-4 4 4-4 4M20 17H4m4-4-4 4 4 4",
  book: "M12 5c-3-2-6-2-9-1v15c3-1 6-1 9 1 3-2 6-2 9-1V4c-3-1-6-1-9 1Zm0 0v15",
  compass: "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM16 8l-2.5 5.5L8 16l2.5-5.5Z",
  link: "m10 13 4-4m-6 2-2 2a4 4 0 0 0 6 6l3-3a4 4 0 0 0 0-6m1 3 2-2a4 4 0 0 0-6-6L9 8a4 4 0 0 0 0 6",
  chat: "M5 3h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H8l-5 3V5a2 2 0 0 1 2-2Zm3 6h8M8 13h5",
  code: "m8 6-6 6 6 6m8-12 6 6-6 6M14 3l-4 18",
  calendar: "M8 2v4m8-4v4M3 9h18M5 4h14a2 2 0 0 1 2 2v14H3V6a2 2 0 0 1 2-2Zm3 10 3 3 5-5",
};

export default function UIIcon({ name, ...props }: SVGProps<SVGSVGElement> & { name: IconName }) {
  return (
    <svg
      width="22"
      height="22"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={name === "more" ? 3.5 : 1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      {...props}
    >
      <path d={paths[name]} />
    </svg>
  );
}
