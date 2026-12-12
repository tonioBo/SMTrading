/**
 * The TV «Andamento della campagna» in the dashboard's language (lib/totalTrend.ts): the
 * `campaign_chart` screen data shaped as an `equity-history` response, then the same
 * maths — the «Totale» gain in € since the campaign start, the campaign goal's expected
 * gain (its `pace`, dashed) and the gap today (AVANTI/INDIETRO), each portfolio's gain as
 * a ranking. Pure. A real-money portfolio (`real`, owner 08/12) is never summed: out of
 * the «Totale» and of the ranking, ranked apart (`real`). With only real accounts (owner
 * 09/12) the gain, headline and ranking are theirs (`realOnly`, «Conti reali»). The real
 * accounts count net of deposits and withdrawals (each portfolio's `flows`), as the
 * dashboard's «Conti reali»: a deposit is not a gain (older servers: no flows, the plain
 * change). The campaign goal's own figures (AVANTI/INDIETRO) are the goal's.
 *
 * Each portfolio's series opens on its value at the campaign start (`start_eur`, the last
 * before it) at `start_at`, then its value of each day at that day's end (`day_ends`: now
 * for today); a portfolio without a value before the start counts from its first one.
 * Older servers (no `start_at`/`day_ends`): the browser's local midnights.
 */
import type {
  EquityHistory,
  EquityHistoryGoalLine,
  EquityHistoryPortfolio,
} from "@/api/hooks/equityHistory";
import type { TvCampaignChartData } from "@/api/tvTypes";
import type { ChartPoint } from "@/lib/lineChart";
import {
  countedPortfolios,
  focusGoal,
  gainPoints,
  goalTrajectory,
  headline,
  netPortfolios,
  ranking,
  realPortfolios,
  totalGainPoints,
  type Headline,
  type RankRow,
} from "@/lib/totalTrend";

const CAMPAIGN_GOAL = "campaign";

const localMidnight = (iso: string, plusDays = 0) => {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(y, m - 1, d + plusDays).getTime();
};

const cents = (v: string | number) => Math.round(Number(v) * 100);

/** The screen data as an `equity-history` response (null before the first day). */
export function campaignHistory(
  data: TvCampaignChartData,
): EquityHistory | null {
  if (data.days.length === 0) return null;
  const now = Date.parse(data.now);
  const startAt =
    data.start_at ?? new Date(localMidnight(data.campaign.start)).toISOString();
  const ends = data.days.map(
    (d, k) =>
      data.day_ends?.[k] ??
      new Date(Math.min(now, localMidnight(d, 1))).toISOString(),
  );
  const portfolios: EquityHistoryPortfolio[] = data.portfolios.map((p) => {
    const series = [
      ...(p.start_eur != null
        ? [{ ts: startAt, equity_eur: p.start_eur }]
        : []),
      ...p.values.flatMap((v, k) =>
        v == null ? [] : [{ ts: ends[k], equity_eur: v }],
      ),
    ];
    const first = series[0]?.equity_eur ?? null;
    const last = series[series.length - 1]?.equity_eur ?? null;
    const change =
      first != null && last != null ? (cents(last) - cents(first)) / 100 : null;
    return {
      id: p.id,
      name: p.name,
      in_totals: !p.real,
      real: p.real === true,
      series,
      first_eur: first,
      last_eur: last,
      change_eur: change == null ? null : change.toFixed(2),
      change_pct:
        change != null && Number(first) > 0
          ? ((change / Number(first)) * 100).toFixed(2)
          : null,
      goal: null,
      ...(p.flows !== undefined && {
        flows: p.flows,
        flows_eur:
          p.flows == null
            ? null
            : (p.flows.reduce((sum, f) => sum + cents(f.eur), 0) / 100).toFixed(
                2,
              ),
      }),
    };
  });
  const g = data.goal;
  const goals: EquityHistoryGoalLine[] =
    g && g.period_start && g.period_end && g.pace
      ? [
          {
            goal_id: CAMPAIGN_GOAL,
            name: g.label || g.name || "Obiettivo",
            horizon: "custom",
            scope: "total",
            portfolio_id: null,
            kind: "min",
            benchmark: null,
            target_pct: g.target_pct,
            period_start: g.period_start,
            period_end: g.period_end,
            base_eur: g.start_eur,
            target_eur: g.target_eur,
            current_eur: g.current_eur,
            ...(g.change_eur !== undefined && {
              change_eur: g.change_eur,
              flows_eur: g.flows_eur,
            }),
            pct: g.pct,
            elapsed_pct: g.elapsed_pct,
            pace: g.pace,
          },
        ]
      : [];
  return {
    range: "1m",
    start: startAt,
    end: data.now,
    goal_pct: null,
    portfolios,
    goals,
    focus_goal_id: goals.length > 0 ? CAMPAIGN_GOAL : null,
  };
}

export interface CampaignTrend {
  gain: ChartPoint[];
  goal: ChartPoint[];
  head: Headline;
  rank: { rows: RankRow[]; axis: number };
  /** the real-money portfolios, ranked apart on their own scale */
  real: { rows: RankRow[]; axis: number };
  /** owner 09/12: no counted portfolio, only real accounts: the gain, headline and
   * ranking are theirs («Conti reali»), `real` is empty */
  realOnly: boolean;
  /** the x axis: the campaign's first and last local midnight (ms) */
  from: number;
  to: number;
}

/** The headline, the two lines and the ranking (null before the first value). */
export function campaignTrend(data: TvCampaignChartData): CampaignTrend | null {
  const h = campaignHistory(data);
  if (!h) return null;
  const real = realPortfolios(h);
  const realNet = netPortfolios(real);
  const realOnly = countedPortfolios(h).length === 0 && real.length > 0;
  const gain = realOnly ? gainPoints(real, { net: true }) : totalGainPoints(h);
  const head = realOnly
    ? headline(h, "1m", { portfolios: realNet })
    : headline(h, "1m");
  if (!head || gain.length === 0) return null;
  const from = Date.parse(h.start!);
  const to = data.end_at
    ? Date.parse(data.end_at)
    : localMidnight(data.campaign.end, 1);
  const [, m, d] = data.campaign.start.split("-");
  return {
    gain,
    goal: goalTrajectory(h, focusGoal(h), gain),
    head: { ...head, since: `dal ${d}/${m}` },
    rank: realOnly ? ranking(h, realNet) : ranking(h),
    real: realOnly ? { rows: [], axis: 0 } : ranking(h, realNet),
    realOnly,
    from,
    to: Math.max(to, gain[gain.length - 1].t),
  };
}
