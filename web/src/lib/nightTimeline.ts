import type { LavoriNotturni as Data } from "@/api/types";

const MIN_WIDTH = 0.6; // % of the night: a job of a few seconds stays visible

export function pct(n: number): string {
  return `${Number(n.toFixed(4))}%`;
}

/** Where a bar sits on the night's track, in percent; null when it falls outside the night. */
export function barStyle(night: Data["notte"], from: string, to: string): { left: string; width: string } | null {
  const start = Date.parse(night.inizio);
  const span = Date.parse(night.fine) - start;
  const a = Math.max(Date.parse(from), start);
  const b = Math.min(Date.parse(to), start + span);
  if (!(span > 0) || b < a || Date.parse(from) >= start + span || Date.parse(to) <= start) return null;
  const width = Math.max(((b - a) / span) * 100, MIN_WIDTH);
  const left = Math.min(((a - start) / span) * 100, 100 - MIN_WIDTH);
  return { left: pct(left), width: pct(width) };
}

