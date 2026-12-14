/** Shared desk and stationery keep the three independent scenes at the same scale. */
export function PreparingDeskBase() {
  return (
    <>
      <ellipse cx="123" cy="163" rx="87" ry="6" fill="var(--color-border)" opacity="0.55" />
      <path
        d="M49 145v15m144-15v15"
        stroke="var(--color-border)"
        strokeWidth="5"
        strokeLinecap="round"
      />
    </>
  );
}

export function PreparingDeskTop() {
  return (
    <>
      <rect x="29" y="139" width="184" height="8" rx="4" fill="var(--color-primary-border)" />
      <path
        d="M35 140h172"
        stroke="var(--color-primary-tint)"
        strokeWidth="2"
        strokeLinecap="round"
      />
    </>
  );
}

export function PreparingNotesStack() {
  return (
    <g stroke="var(--color-primary-border)" strokeWidth="1">
      <path d="m173 124 29 2-5 12-29-2Z" fill="var(--color-primary-tint)" />
      <path d="m175 120 29 2-5 12-29-2Z" fill="var(--color-bg)" />
      <path d="m177 116 29 2-5 12-29-2Z" fill="var(--color-primary-surface)" />
    </g>
  );
}
