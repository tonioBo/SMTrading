import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";
import type {
  EquityPoint,
  GoalBenchmark,
  GoalHorizon,
  GoalKind,
  GoalScope,
} from "@/api/types";

/** `wtd` («Settimana in corso»): from this week's local Monday 00:00, the weekly goal's
 * period start, so its «Totale» % is the weekly total goal's %. `goal` («Obiettivo», the
 * dashboard): the focus goal's period (`focus_goal_id`), its «Totale» change is the goal's
 * progress; without a focus goal the last 30 days. */
export type EquityHistoryRange =
  "2h" | "6h" | "12h" | "1d" | "wtd" | "1w" | "1m" | "3m" | "all" | "goal";

/** Ranges drawn with hours on the x axis (the rest: dates). */
export const HOURLY_RANGES: ReadonlySet<EquityHistoryRange> = new Set([
  "2h",
  "6h",
  "12h",
  "1d",
]);

export const EQUITY_HISTORY_RANGES: {
  label: string;
  value: EquityHistoryRange;
}[] = [
  { label: "2h", value: "2h" },
  { label: "6h", value: "6h" },
  { label: "12h", value: "12h" },
  { label: "1g", value: "1d" },
  { label: "Sett.", value: "wtd" },
  { label: "1s", value: "1w" },
  { label: "1m", value: "1m" },
  { label: "3m", value: "3m" },
  { label: "tutto", value: "all" },
];

/** The dashboard's ranges: the goal's period first (its default). */
export const TOTAL_TREND_RANGES: {
  label: string;
  value: EquityHistoryRange;
}[] = [{ label: "Obiettivo", value: "goal" }, ...EQUITY_HISTORY_RANGES];

/** The weekly goal of a portfolio («Sett.» and «1s» only, while the goal is on). */
export interface EquityHistoryGoal {
  week_start: string;
  base_eur: string;
  target_eur: string;
}

export interface EquityHistoryPortfolio {
  id: string;
  name: string;
  series: EquityPoint[];
  first_eur: string | null;
  last_eur: string | null;
  change_eur: string | null;
  change_pct: string | null;
  goal: EquityHistoryGoal | null;
  /** false: left out of the totals (`portfolios.in_totals`): no part of the «Totale» line
   * nor of the total goals' base */
  in_totals?: boolean;
  /** true: on a real-money link: shown apart («Conti reali»), never in the «Totale»
   * (absent from older servers) */
  real?: boolean;
  /** its deposits and withdrawals after its first point, in € (absent from older
   * servers; null: a currency without a rate): taken out of the change in «Conti reali» */
  flows?: { ts: string; eur: string }[] | null;
  flows_eur?: string | null;
}

/** An active goal whose current period overlaps the range (every range): dashboard =
 * total goals and the listed portfolios' goals; one portfolio = its goals only.
 * `period_start`/`period_end`: ISO instants of the local midnights opening/closing it. */
export interface EquityHistoryGoalLine {
  goal_id: string;
  name: string;
  horizon: GoalHorizon;
  scope: GoalScope;
  portfolio_id: string | null;
  kind: GoalKind;
  /** beat_index only (absent from older servers) */
  benchmark?: GoalBenchmark | null;
  target_pct: string;
  period_start: string;
  period_end: string;
  base_eur: string | null;
  target_eur: string | null;
  /** the goal's progress now (as the Goals page); absent from older servers */
  current_eur?: string | null;
  /** owner 11/12: the period's deposits minus withdrawals and the change net of them
   * (current − base − flows): the goal's gain; null without a rate */
  flows_eur?: string | null;
  change_eur?: string | null;
  pct?: string | null;
  elapsed_pct?: string;
  /** min goals: the expected gain in € from the goal's start (target × elapsed business
   * time) at each local midnight of the period up to now, and at now */
  pace?: { ts: string; eur: string }[];
}

export interface EquityHistory {
  range: EquityHistoryRange;
  start: string | null;
  end: string;
  goal_pct: string | null;
  portfolios: EquityHistoryPortfolio[];
  /** absent from older servers */
  goals?: EquityHistoryGoalLine[];
  /** the index of each beat_index goal overlapping the range: its % in EUR over time */
  benchmarks?: Record<string, { ts: string; pct: string }[]>;
  /** the dashboard's focus goal: the first active total «at least» goal running today
   * (absent from older servers) */
  focus_goal_id?: string | null;
}

/** New snapshots arrive every 5 minutes: refresh at that pace. */
export const EQUITY_HISTORY_REFRESH_MS = 5 * 60_000;

/** `GET /api/portfolios/equity-history`: every live portfolio, or one (`portfolioId`). */
/** `keepPrevious`: while another range loads, the last answer stays (the card does not
 * empty and jump, revisione 15/12 1·I8); its `range` says which one it is. */
export function useEquityHistory(
  range: EquityHistoryRange,
  portfolioId?: string,
  { keepPrevious = false }: { keepPrevious?: boolean } = {},
) {
  const qs = new URLSearchParams({ range });
  if (portfolioId) qs.set("portfolio_id", portfolioId);
  return useQuery({
    queryKey: ["equity-history", portfolioId ?? "all", range],
    queryFn: () =>
      apiFetch<EquityHistory>(`/api/portfolios/equity-history?${qs}`),
    refetchInterval: EQUITY_HISTORY_REFRESH_MS,
    placeholderData: keepPrevious ? keepPreviousData : undefined,
  });
}
