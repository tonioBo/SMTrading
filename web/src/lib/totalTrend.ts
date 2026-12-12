/**
 * The «Andamento» of the dashboard (TotalTrendCard), of the portfolio page
 * (PortfolioTrendCard: one portfolio against its own goal) and of the TV
 * (tv/campaignTrend.ts): how much the portfolios counted in the totals gained, whether
 * that is on the goal's pace, and which portfolio does better. From an
 * `equity-history` response (or one shaped like it); pure. The functions take the
 * portfolios summed (default: the counted ones) and the goal's scope (default: total).
 *
 * - The gain is the «Totale»: Σ equity of the counted portfolios (`in_totals`, not
 *   archived; the twins and the real-money portfolios are never counted) minus Σ their first point in the range, in €,
 *   net of their deposits and withdrawals (`flows`, owner 11/12: as the goals; an older
 *   server or a currency without a rate: the plain change).
 *   Over the `goal` range the series open on the goal's own start, so it is the goal's
 *   progress (the headline uses the goal's own `change_eur` there, current − base −
 *   flows: the figure of the Goals page).
 * - The pace is the server's (`goals.progress.status_of`): target × elapsed time, elapsed
 *   in business days — the straight line from 0 at the period start to the target at its
 *   end, flat on days without markets. `pace` is that expected gain in € from the goal's
 *   start; drawn against a range that does not start with the goal it is shifted by
 *   (goal start − range start), the «Totale» gain at the goal's start.
 */
import type {
  EquityHistory,
  EquityHistoryGoalLine,
  EquityHistoryPortfolio,
  EquityHistoryRange,
} from "@/api/hooks/equityHistory";
import type { GoalScope } from "@/api/types";
import { nearestIndex, timeLabel, type ChartPoint } from "@/lib/lineChart";

/** The portfolios of the «Totale»: counted in the totals, with data in the range; a
 * real-money one (`real`) never, whatever its flag (real money is never summed with the
 * simulated one). */
export function countedPortfolios(
  data: EquityHistory,
): EquityHistoryPortfolio[] {
  return data.portfolios.filter(
    (p) => p.in_totals !== false && !p.real && p.series.length > 0,
  );
}

/** The real-money portfolios (`real`) with data in the range: shown apart, never summed. */
export function realPortfolios(data: EquityHistory): EquityHistoryPortfolio[] {
  return data.portfolios.filter((p) => p.real === true && p.series.length > 0);
}

const cents = (v: string | number) => Math.round(Number(v) * 100);

/** Σ first points of the portfolios summed (€): the zero of the chart. */
export function rangeBase(
  data: EquityHistory,
  portfolios: EquityHistoryPortfolio[] = countedPortfolios(data),
): number {
  return (
    portfolios
      .filter((p) => p.series.length > 0)
      .reduce((sum, p) => sum + cents(p.series[0].equity_eur), 0) / 100
  );
}

/**
 * The «Totale» gain in € since the range start, on the union of the counted portfolios'
 * timestamps (each carried forward from its last point; one appearing mid-range counts
 * from its first point, so it adds no jump).
 */
export function totalGainPoints(data: EquityHistory): ChartPoint[] {
  const counted = countedPortfolios(data);
  return gainPoints(counted, { net: valuedFlows(counted) });
}

/** Every portfolio carries its flows in EUR (not an older server, no currency without a
 * rate): its gain can be net of them. */
export function valuedFlows(portfolios: EquityHistoryPortfolio[]): boolean {
  return portfolios.length > 0 && portfolios.every((p) => p.flows_eur != null);
}

/** The goal's own gain in €: its `change_eur` (net of the flows), else current − base
 * (older servers). */
function goalGain(goal: EquityHistoryGoalLine): number {
  if (goal.change_eur != null) return cents(goal.change_eur);
  return cents(goal.current_eur!) - cents(goal.base_eur!);
}

/** The gain in € since the range start of `portfolios` summed (see totalGainPoints);
 * `net`: less each portfolio's deposits and withdrawals (`flows`) its own point carried at
 * that time already holds (as the server's `flows_eur`), so a deposit is neither a gain
 * nor, before the next snapshot, a loss («Conti reali»). */
export function gainPoints(
  portfolios: EquityHistoryPortfolio[],
  { net = false }: { net?: boolean } = {},
): ChartPoint[] {
  const shown = portfolios.filter((p) => p.series.length > 0);
  const series = shown.map((p) =>
    p.series.map((s) => ({ t: Date.parse(s.ts), v: cents(s.equity_eur) })),
  );
  const flows = shown.map((p) =>
    (net ? (p.flows ?? []) : [])
      .map((f) => ({ t: Date.parse(f.ts), v: cents(f.eur) }))
      .sort((a, b) => a.t - b.t),
  );
  const times = [...new Set(series.flatMap((s) => s.map((p) => p.t)))]
    .filter(Number.isFinite)
    .sort((a, b) => a - b);
  const at = series.map(() => -1);
  return times.map((t) => {
    let gain = 0;
    series.forEach((s, i) => {
      while (at[i] + 1 < s.length && s[at[i] + 1].t <= t) at[i] += 1;
      if (at[i] >= 0)
        gain +=
          s[at[i]].v -
          s[0].v -
          // only the flows its own current point already holds: another portfolio's point
          // between a deposit and this one's next snapshot must not draw the deposit as a loss
          flows[i]
            .filter((f) => f.t <= s[at[i]].t)
            .reduce((sum, f) => sum + f.v, 0);
    });
    return { t, v: gain / 100 };
  });
}

/**
 * `portfolios` with their change net of deposits and withdrawals (`flows_eur`): change −
 * flows in €, and in % of their first point; unchanged without `flows_eur` (an older
 * server, or no rate). For ranking() and headline() in «Conti reali».
 */
export function netPortfolios(
  portfolios: EquityHistoryPortfolio[],
): EquityHistoryPortfolio[] {
  return portfolios.map((p) => {
    if (p.change_eur == null || p.flows_eur == null) return p;
    const change = cents(p.change_eur) - cents(p.flows_eur);
    const first = p.series.length > 0 ? cents(p.series[0].equity_eur) : 0;
    return {
      ...p,
      change_eur: (change / 100).toFixed(2),
      change_pct: first > 0 ? ((change / first) * 100).toFixed(2) : null,
    };
  });
}

/** The counted portfolios with their change net of the flows when they all carry them
 * (see totalGainPoints). */
function countedNet(data: EquityHistory): EquityHistoryPortfolio[] {
  const counted = countedPortfolios(data);
  return valuedFlows(counted) ? netPortfolios(counted) : counted;
}

/** The focus goal (`focus_goal_id`: the first active «at least» goal running today, of
 * `scope`: total on the dashboard, the portfolio's own on its page) when the response
 * lists it, else null. */
export function focusGoal(
  data: EquityHistory,
  scope: GoalScope = "total",
): EquityHistoryGoalLine | null {
  if (!data.focus_goal_id) return null;
  return (
    data.goals?.find(
      (g) =>
        g.goal_id === data.focus_goal_id &&
        g.scope === scope &&
        g.kind === "min",
    ) ?? null
  );
}

/** The value of a piecewise linear line at `t`, null outside it. */
export function interpolate(points: ChartPoint[], t: number): number | null {
  if (points.length === 0 || t < points[0].t || t > points[points.length - 1].t)
    return null;
  let i = 0;
  while (i + 1 < points.length && points[i + 1].t < t) i += 1;
  const a = points[i];
  const b = points[i + 1];
  if (!b || b.t === a.t || t <= a.t) return a.v;
  return a.v + ((b.v - a.v) * (t - a.t)) / (b.t - a.t);
}

/**
 * The goal's expected gain drawn on the chart (€ since the range start): the `pace`
 * shifted by (goal base − range base), from the first point of `gain` on (where the
 * range overlaps the goal's period); empty without a pace.
 */
export function goalTrajectory(
  data: EquityHistory,
  goal: EquityHistoryGoalLine | null,
  gain: ChartPoint[],
  portfolios?: EquityHistoryPortfolio[],
): ChartPoint[] {
  const pace = (goal?.pace ?? [])
    .map((p) => ({ t: Date.parse(p.ts), v: Number(p.eur) }))
    .filter((p) => Number.isFinite(p.t) && Number.isFinite(p.v));
  if (!goal || goal.base_eur == null || pace.length === 0 || gain.length === 0)
    return [];
  const offset =
    (cents(goal.base_eur) - Math.round(rangeBase(data, portfolios) * 100)) /
    100;
  const from = gain[0].t;
  if (pace[pace.length - 1].t < from) return [];
  const out = pace
    .filter((p) => p.t >= from)
    .map((p) => ({ t: p.t, v: round2(p.v + offset) }));
  const first = interpolate(pace, from);
  if (first != null && (out.length === 0 || out[0].t > from))
    out.unshift({ t: from, v: round2(first + offset) });
  return out;
}

const round2 = (v: number) => Math.round(v * 100) / 100;

const SINCE: Record<EquityHistoryRange, string> = {
  "2h": "nelle ultime 2 ore",
  "6h": "nelle ultime 6 ore",
  "12h": "nelle ultime 12 ore",
  "1d": "nelle ultime 24 ore",
  wtd: "da lunedì",
  "1w": "negli ultimi 7 giorni",
  "1m": "negli ultimi 30 giorni",
  "3m": "negli ultimi 3 mesi",
  all: "dall'inizio",
  goal: "negli ultimi 30 giorni",
};

export interface GoalPace {
  name: string;
  target_pct: number;
  /** the period's last day (ms) */
  end: number;
  /** where the goal says we should be today, in % and € from its start */
  expected_pct: number;
  expected_eur: number;
  /** the goal's own gain (net of the flows) minus the expected one: ≥ 0 ahead */
  gap_eur: number;
}

export interface Headline {
  gain_eur: number;
  gain_pct: number | null;
  since: string;
  goal: GoalPace | null;
}

/**
 * The two lines above the chart: the «Totale» gain over the range (over `goal`: the
 * goal's own figures, as on the Goals page) and, with a focus goal, where it says we
 * should be today and the gap in €. Null without counted portfolios.
 */
export function headline(
  data: EquityHistory,
  range: EquityHistoryRange,
  opts: { portfolios?: EquityHistoryPortfolio[]; scope?: GoalScope } = {},
): Headline | null {
  const counted = (opts.portfolios ?? countedNet(data)).filter(
    (p) => p.series.length > 0,
  );
  const goal = focusGoal(data, opts.scope);
  // a goal whose flows have no rate (`change_eur` null) has no figures of its own
  const own =
    goal &&
    goal.base_eur != null &&
    goal.current_eur != null &&
    goal.change_eur !== null
      ? goal
      : null;
  let gain_eur: number;
  let gain_pct: number | null;
  let since = SINCE[range];
  if (range === "goal" && own) {
    gain_eur = goalGain(own) / 100;
    gain_pct = own.pct == null ? null : Number(own.pct);
    since = `dal ${timeLabel(Date.parse(own.period_start), "day")} (inizio obiettivo)`;
  } else {
    if (counted.length === 0) return null;
    const change = counted.reduce(
      (sum, p) => sum + cents(p.change_eur ?? 0),
      0,
    );
    const base = Math.round(rangeBase(data, counted) * 100);
    gain_eur = change / 100;
    gain_pct = base > 0 ? (change / base) * 100 : null;
  }
  let pace: GoalPace | null = null;
  const last = own?.pace?.[own.pace.length - 1];
  if (own && last && own.elapsed_pct != null) {
    const expected_eur = Number(last.eur);
    const target = Number(own.target_pct);
    pace = {
      name: own.name,
      target_pct: target,
      end: Date.parse(own.period_end) - 1,
      expected_pct: (target * Number(own.elapsed_pct)) / 100,
      expected_eur,
      gap_eur: (goalGain(own) - cents(expected_eur)) / 100,
    };
  }
  return { gain_eur, gain_pct, since, goal: pace };
}

export interface RankRow {
  id: string;
  name: string;
  change_eur: number;
  change_pct: number | null;
  /** the bar: where it starts and its width, in % of the track (0 € at `axis`) */
  left: number;
  width: number;
}

/**
 * «Portafogli»: the counted portfolios (or `portfolios`: the real-money ones, ranked
 * apart) by € gained over the range, best first. The bars share one scale: the zero
 * axis sits where the largest loss ends (0% without losses), a gain grows right of it,
 * a loss left.
 */
export function ranking(
  data: EquityHistory,
  portfolios: EquityHistoryPortfolio[] = countedNet(data),
): { rows: RankRow[]; axis: number } {
  const items = portfolios
    .filter((p) => p.change_eur != null)
    .map((p) => ({
      id: p.id,
      name: p.name,
      change_eur: cents(p.change_eur!) / 100,
      change_pct: p.change_pct == null ? null : Number(p.change_pct),
    }))
    .sort(
      (a, b) =>
        b.change_eur - a.change_eur || a.name.localeCompare(b.name, "it"),
    );
  const up = Math.max(0, ...items.map((i) => i.change_eur));
  const down = Math.max(0, ...items.map((i) => -i.change_eur));
  const span = up + down;
  const axis = span > 0 ? (down / span) * 100 : 0;
  const rows = items.map((i) => {
    const width = span > 0 ? (Math.abs(i.change_eur) / span) * 100 : 0;
    return { ...i, width, left: i.change_eur < 0 ? axis - width : axis };
  });
  return { rows, axis };
}

export interface TrendTip {
  total: number;
  goal: number | null;
  /** total − goal: ≥ 0 ahead */
  gap: number | null;
}

/** The crosshair at `t`: the «Totale» gain (its nearest point), the goal there (only
 * within its line) and the gap. */
export function trendTip(
  gain: ChartPoint[],
  trajectory: ChartPoint[],
  t: number,
): TrendTip | null {
  if (gain.length === 0) return null;
  const p = gain[nearestIndex(gain, t)];
  const goal = interpolate(trajectory, p.t);
  return {
    total: p.v,
    goal: goal == null ? null : round2(goal),
    gap: goal == null ? null : round2(p.v - goal),
  };
}

export interface PortfolioTrend {
  gain: ChartPoint[];
  goal: ChartPoint[];
  head: Headline | null;
  /** true: the gain and the headline are net of deposits and withdrawals */
  net: boolean;
  /** when net and there were some in the range: their sum in € and what they were */
  flows: { eur: number; kind: "deposit" | "withdrawal" | "both" } | null;
}

/**
 * The portfolio page's «Andamento» (PortfolioTrendCard) for `portfolioId`. Owner 09/12:
 * the change is net of deposits and withdrawals (`flows`), as the dashboard's «Conti
 * reali» counts it — the cards of the real accounts sum to that figure over the same
 * range; owner 11/12: with its own goal too, the goal's measure is net of them as well, so
 * the gain and the goal's pace stay on one scale. Without `flows_eur` (an older server, a
 * currency without a rate) the plain change.
 */
export function portfolioTrend(
  data: EquityHistory,
  range: EquityHistoryRange,
  portfolioId: string,
): PortfolioTrend {
  const mine = data.portfolios.filter((p) => p.id === portfolioId);
  const goal = focusGoal(data, "portfolio");
  const net = valuedFlows(mine);
  const gain = gainPoints(mine, { net });
  const head = headline(data, range, {
    portfolios: net ? netPortfolios(mine) : mine,
    scope: "portfolio",
  });
  let flows: PortfolioTrend["flows"] = null;
  if (net) {
    const total = mine.reduce((sum, p) => sum + cents(p.flows_eur!), 0);
    const moves = mine.flatMap((p) => p.flows ?? []).map((f) => cents(f.eur));
    const ins = moves.some((v) => v > 0);
    const outs = moves.some((v) => v < 0);
    if (total !== 0 || (ins && outs))
      flows = {
        eur: total / 100,
        kind: ins && outs ? "both" : total < 0 ? "withdrawal" : "deposit",
      };
  }
  return {
    gain,
    goal: goalTrajectory(data, goal, gain, mine),
    head,
    net,
    flows,
  };
}
