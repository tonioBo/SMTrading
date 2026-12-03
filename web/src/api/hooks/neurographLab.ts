import { useMutation, useQuery } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";
import type { ApiBar } from "@/lib/priceChart";

/** «Neurograph»: the agents' Neurograph tools by hand (`/api/neurograph-lab`, admin only). The answers are the
 * tools' own (get_forecast, get_bracket_odds): risk measures, never an order. */

export interface ForecastEvent {
  type: string;
  date: string;
  in_bars: number;
}

export interface Forecast {
  symbol: string;
  timeframe: string;
  horizon: number;
  model: string;
  as_of: string;
  last_close: string;
  bars_used: number;
  sigma_pct: string;
  range80_pct: [string, string];
  range80_price: [string, string];
  /** q10 … q90 of the price at each step ahead */
  steps: { step: number; price: Record<string, string> }[];
  events: ForecastEvent[];
  note: string;
}

export type Level = "low" | "normal" | "high" | null;

export interface Regime {
  model: string | null;
  volatility: { sigma_pct: number; recent_pct: number | null; percentile: number | null; level: Level; history_bars: number };
  movement: {
    return_20_pct: number | null;
    return_60_pct: number | null;
    from_high_20_pct: number;
    from_high_252_pct: number;
    position_252: number | null;
    bars_used: number;
  };
  together: { avg_correlation_20: number; percentile: number; level: Level; symbols: number; as_of: string } | null;
  events: ForecastEvent[];
  open_gap:
    | { available: true; us_session: string; us_session_pct: number; expected_eu_index_gap_pct: number; historical_correlation: number }
    | { available: false; reason: string }
    | null;
  note: string;
}

export interface LabAnswer {
  symbol: string;
  name: string;
  asset_class: string;
  timeframe: "1d" | "1h";
  horizon: number;
  bars: ApiBar[];
  forecast: Forecast | null;
  /** get_regime: the risk context right now (a description, never a forecast) */
  regime: Regime | null;
  error: { code: string; message: string } | null;
}

export interface BracketIn {
  side: "buy" | "sell";
  stop: number;
  target: number;
  entry?: number;
  timeframe: "1d" | "1h";
  horizon: number;
}

export interface BracketOdds {
  symbol: string;
  side: "buy" | "sell";
  entry: string;
  stop: string;
  target: string;
  horizon: number;
  model: string;
  p_target_first: string;
  p_stop_first: string;
  p_neither: string;
  avg_bars_to_exit: string;
  gain_pct: string;
  loss_pct: string;
  expected_pct_after_costs: string;
  events: ForecastEvent[];
  note: string;
}

export function useNeurographLab(symbol: string, timeframe: "1d" | "1h", horizon: number) {
  return useQuery({
    queryKey: ["neurograph-lab", symbol, timeframe, horizon],
    queryFn: () =>
      apiFetch<LabAnswer>(`/api/neurograph-lab/${encodeURIComponent(symbol)}?timeframe=${timeframe}&horizon=${horizon}`),
    enabled: symbol.length > 0,
    staleTime: 60_000,
    retry: false,
  });
}

/** one MCP tool that calls Neurograph, with the agents' use of it (`/api/neurograph-lab/tools`) */
export interface ExposedTool {
  name: string;
  label_it: string;
  calls_24h: number;
  calls_7d: number;
  errors_24h: number;
  errors_7d: number;
  last_call: string | null;
  used_by_7d: string[];
}

export interface ExposedTools {
  tools: ExposedTool[];
  /** the active agents: every one can call these tools */
  agents: string[];
  at: string;
}

export function useNeurographTools() {
  return useQuery({
    queryKey: ["neurograph-lab", "tools"],
    queryFn: () => apiFetch<ExposedTools>("/api/neurograph-lab/tools"),
    staleTime: 60_000,
    refetchInterval: 60_000,
  });
}

export function useBracketOdds(symbol: string) {
  return useMutation({
    mutationFn: (body: BracketIn) =>
      apiFetch<BracketOdds>(`/api/neurograph-lab/${encodeURIComponent(symbol)}/bracket`, { method: "POST", body }),
  });
}
