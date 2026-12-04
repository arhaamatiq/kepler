// Scenario time is seconds from the scenario epoch.

export function clock(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  const pad = (n: number) => String(n).padStart(2, "0");
  return `T+${pad(Math.floor(s / 3600))}:${pad(Math.floor((s % 3600) / 60))}:${pad(s % 60)}`;
}

export function utc(epoch: string, seconds: number): string {
  const date = new Date(Date.parse(epoch.endsWith("Z") ? epoch : `${epoch}Z`) + seconds * 1000);
  return `${date.toISOString().slice(11, 19)} UTC`;
}

export function percentile(values: number[], q: number): number | null {
  if (values.length === 0) return null;
  const sorted = [...values].sort((a, b) => a - b);
  return sorted[Math.min(sorted.length - 1, Math.floor(q * sorted.length))];
}
