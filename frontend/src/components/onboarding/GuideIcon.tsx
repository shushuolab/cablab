export type GuideIconName = "path" | "memory" | "cards" | "chat" | "audio";
const SHAPES: Record<GuideIconName, React.ReactNode> = {
  path: (
    <>
      <path d="M5 18V7a3 3 0 0 1 6 0v10a3 3 0 0 0 6 0V6" />
      <circle cx="5" cy="19" r="2" />
      <path d="m14 7 3-3 3 3" />
    </>
  ),
  memory: (
    <>
      <path d="M7 4h10a2 2 0 0 1 2 2v13H7a3 3 0 0 1 0-6h12M7 4v9M5 19V6a2 2 0 0 1 2-2" />
      <path d="M11 8h4m-4 3h2" />
    </>
  ),
  cards: (
    <>
      <rect x="8" y="6" width="12" height="15" rx="3" />
      <path d="M5 17 3 6a3 3 0 0 1 2-3l8-1M12 11h4m-4 4h2" />
    </>
  ),
  chat: (
    <>
      <path d="M20 11a8 8 0 0 1-8 8H4l1-5a8 8 0 1 1 15-3Z" />
      <path d="M8 10h8m-8 4h5" />
    </>
  ),
  audio: (
    <>
      <path d="M4 14v-3a8 8 0 0 1 16 0v3" />
      <rect x="3" y="12" width="4" height="8" rx="2" />
      <rect x="17" y="12" width="4" height="8" rx="2" />
    </>
  ),
};
export default function GuideIcon({ name, size = 20 }: { name: GuideIconName; size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {SHAPES[name]}
    </svg>
  );
}
