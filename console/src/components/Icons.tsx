const hidden = { "aria-hidden": true, focusable: false } as const;

// The mark: a body, an inclined orbit and one satellite on it.
export function Mark() {
  return (
    <svg viewBox="0 0 24 24" fill="none" {...hidden}>
      <ellipse cx="12" cy="12" rx="10.4" ry="4.6" transform="rotate(-32 12 12)" stroke="currentColor" strokeWidth="1.3" opacity="0.55" />
      <circle cx="12" cy="12" r="3.4" fill="currentColor" />
      <circle cx="20.8" cy="6.5" r="1.7" fill="currentColor" />
    </svg>
  );
}

export function Play() {
  return <svg viewBox="0 0 12 12" fill="currentColor" {...hidden}><path d="M3 1.2v9.6a.6.6 0 0 0 .92.5l7.3-4.8a.6.6 0 0 0 0-1L3.92.7A.6.6 0 0 0 3 1.2Z" /></svg>;
}

export function Pause() {
  return <svg viewBox="0 0 12 12" fill="currentColor" {...hidden}><rect x="2" y="1" width="3" height="10" rx="0.8" /><rect x="7" y="1" width="3" height="10" rx="0.8" /></svg>;
}

export function Send() {
  return (
    <svg viewBox="0 0 14 14" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" {...hidden}>
      <path d="M7 12V2M2.5 6.5 7 2l4.5 4.5" />
    </svg>
  );
}

export function Check() {
  return (
    <svg viewBox="0 0 12 12" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" {...hidden}>
      <path d="m2 6.4 2.6 2.6L10 3.4" />
    </svg>
  );
}
