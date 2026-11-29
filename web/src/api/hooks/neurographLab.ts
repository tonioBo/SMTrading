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

export interface LabAnswer {
  symbol: string;
  name: string;
  asset_class: string;
  timeframe: "1d" | "1h";
  horizon: number;
  bars: ApiBar[];
  forecast: Forecast | null;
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

export function useBracketOdds(symbol: string) {
  return useMutation({
    mutationFn: (body: BracketIn) =>
      apiFetch<BracketOdds>(`/api/neurograph-lab/${encodeURIComponent(symbol)}/bracket`, { method: "POST", body }),
  });
}
