/** "3 s ago", "2 min ago". Whole numbers only, so it changes once a second at most. */
export function agoText(sinceMs: number | null, nowMs: number): string {
  if (sinceMs === null) return 'never';
  const s = Math.max(0, Math.floor((nowMs - sinceMs) / 1000));
  if (s < 60) return `${s} s ago`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} min ago`;
  return `${Math.floor(m / 60)} h ago`;
}
