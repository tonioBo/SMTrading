/**
 * Data of the «Neurograph» page's chart: the forecast's quantiles become lines that start at the last close and go
 * `horizon` bars ahead. Pure functions (the chart library is only in the lazily loaded component).
 *
 * The future times are indicative: one bar per day (weekdays only outside crypto) or per hour; the steps are bars,
 * not calendar days.
 */
import type { Forecast } from "@/api/hooks/neurographLab";
import type { Candle, PricePoint } from "@/lib/priceChart";

const DAY = 86_400;

/** The times of the next `n` bars after `last` (UTC seconds). */
export function futureTimes(last: number, n: number, timeframe: "1d" | "1h", assetClass: string): number[] {
  const out: number[] = [];
  let t = last;
  const step = timeframe === "1d" ? DAY : 3_600;
  const weekdays = timeframe === "1d" && assetClass !== "crypto";
  while (out.length < n) {
    t += step;
    const dow = new Date(t * 1000).getUTCDay();
    if (weekdays && (dow === 0 || dow === 6)) continue;
    out.push(t);
  }
  return out;
}

export type FanKey = "q10" | "q50" | "q90";

/** The q10, q50 and q90 lines from the last candle to the horizon (empty when there is no forecast). */
export function fanLines(candles: Candle[], forecast: Forecast | null, timeframe: "1d" | "1h", assetClass: string): Record<FanKey, PricePoint[]> {
  const empty = { q10: [], q50: [], q90: [] };
  const last = candles[candles.length - 1];
  if (!last || !forecast || forecast.steps.length === 0) return empty;
  const times = futureTimes(last.time, forecast.steps.length, timeframe, assetClass);
  const line = (k: FanKey): PricePoint[] => {
    const pts = forecast.steps.map((s, i) => ({ time: times[i], value: Number(s.price[k]) }));
    if (pts.some((p) => !Number.isFinite(p.value))) return [];
    return [{ time: last.time, value: last.close }, ...pts];
  };
  return { q10: line("q10"), q50: line("q50"), q90: line("q90") };
}

/** "0.326" → "33 %" */
export function pctOf(p: string): string {
  const v = Number(p);
  return Number.isFinite(v) ? `${Math.round(100 * v)} %` : "—";
}

export const EVENT_LABEL: Record<string, string> = {
  earnings: "Trimestrale",
  fed: "Fed",
  ecb: "BCE",
  us_cpi: "Inflazione USA",
  us_jobs: "Lavoro USA",
};
