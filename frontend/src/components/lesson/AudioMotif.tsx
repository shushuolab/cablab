/** Decorative identity shared by the scenario entrance, classroom and history. */
export default function AudioMotif({
  variant = "orbit",
  compact = false,
}: {
  variant?: "orbit" | "conversation" | "wave";
  compact?: boolean;
}) {
  return (
    <span
      className={`sound-motif sound-motif--${variant}${compact ? " sound-motif--compact" : ""}`}
      aria-hidden="true"
    >
      {variant === "conversation" ? (
        <>
          <span className="sound-bubble">
            <i />
            <i />
            <i />
          </span>
          <span className="sound-bubble">
            <i />
            <i />
            <i />
          </span>
        </>
      ) : (
        <span className="sound-wave">
          {[9, 17, 27, 40, 30, 19, 35, 44, 27, 16, 8].map((height, index) => (
            <i key={index} style={{ height, opacity: 0.4 + (index % 4) * 0.18 }} />
          ))}
        </span>
      )}
    </span>
  );
}
