/** Types of the «Mercati» page (plan 22): search, facets, instrument sheet, sector map. */
import type { AssetClass, Instrument, Quote } from "@/api/types";
import type { NewsMark } from "@/api/marketsV2Types";

export type SearchMatch = "symbol" | "name" | "index" | "sector" | "industry";

export interface SearchHit extends Instrument {
  score: number;
  match: SearchMatch;
}

export interface SearchResponse {
  query: string;
  items: SearchHit[];
}

export type LiquidityBand = "high" | "mid" | "low" | "none";

export interface Facets {
  sectors: { sector: string; count: number }[];
  indices: { code: string; label: string; count: number }[];
  universes: { code: string; label: string }[];
  /** the list's filters with their counts (active instruments) */
  asset_classes?: { code: AssetClass; count: number }[];
  markets?: { code: string; count: number; country: string | null }[];
  countries?: { code: string; label: string; count: number }[];
  currencies?: { code: string; count: number }[];
  liquidity?: { code: LiquidityBand; label: string; count: number }[];
  total?: number;
  sector_list: string[];
  etf_types: string[];
}

export type QuickFilter = "portfolio" | "watchlist" | "favorites" | "followed" | "strategy" | "signal" | "recent";
/** server sorts; liquidity, change (1 day), chg_1w, chg_1m, chg_ytd and close are the
 * figures at the last close (instruments without them last) */
export type InstrumentSort = "symbol" | "name" | "sector" | "market" | "asset_class" | "created_at" | "liquidity" | "change" | "chg_1w" | "chg_1m" | "chg_ytd" | "close";

/** An instrument's figures at the last close (precomputed daily bars, database only). */
export interface InstrumentMetrics {
  as_of: string;
  close: string;
  chg_1d: string | null;
  chg_1w: string | null;
  chg_1m: string | null;
  chg_ytd: string | null;
  volume: string | null;
  /** close × average volume of 20 sessions, in the instrument's currency (an estimate) */
  turnover: string | null;
  liquidity: LiquidityBand;
}

export interface InstrumentRow extends Instrument {
  metrics?: InstrumentMetrics | null;
}

export interface InstrumentListPage {
  items: InstrumentRow[];
  total: number;
  offset: number;
  limit: number;
}

export interface InstrumentOverview {
  instrument: Instrument;
  /** a US stock/ETF with the options switch on: the «Opzioni» section (missing on an older api) */
  options_available?: boolean;
  market_status: { market: string; is_open: boolean; next_open: string | null; next_close: string | null } | null;
  positions: { portfolio_id: string; portfolio_name: string; qty: string; avg_price: string; opened_at: string | null }[];
  open_orders: {
    id: string;
    portfolio_id: string;
    portfolio_name: string;
    side: "buy" | "sell";
    type: string;
    qty: string | null;
    notional: string | null;
    limit_price: string | null;
    stop_price: string | null;
    role: string | null;
    status: string;
    created_at: string;
  }[];
  /** our latest executions on it, newest first (the chart's markers) */
  fills?: { id: string; order_id: string; portfolio_id: string; portfolio_name: string; side: "buy" | "sell"; qty: string; price: string; role: string | null; ts: string }[];
  watchlists: { agent: string; watchlist: string }[];
  strategies: { ref: string; name: string; type: string | null; timeframe: string | null; portfolios: string[] }[];
  decisions: { id: number; kind: string; summary: string; created_at: string }[];
  /** from the cached «Segnali» answer; null when there is none yet */
  signals:
    | {
        ref: string;
        name: string;
        portfolio_name: string | null;
        indicator: string | null;
        direction: string | null;
        threshold: string | null;
        distance: string | null;
        triggered_now: boolean | null;
        position: { qty: string; avg_price: string } | null;
        as_of: string | null;
      }[]
    | null;
}

export interface DayChange {
  last: string;
  prev_close: string;
  change_pct: string;
  ts: string;
  provider: string;
}

/** A bar of the sheet's chart (OHLCV; old cached answers had the close only). */
export interface InstrumentBar {
  ts: string;
  open?: string;
  high?: string;
  low?: string;
  close: string;
  volume?: string;
}

/** `GET /api/instruments/{symbol}/bars`: the closed bars of a window (the trade chart). */
export interface InstrumentBars {
  symbol: string;
  timeframe: "1d" | "1h";
  bars: InstrumentBar[];
  error: string | null;
}

export interface InstrumentMarket {
  symbol: string;
  timeframe: "1d" | "1h";
  quote: Quote | null;
  day_change: DayChange | null;
  bars: InstrumentBar[];
  indicators: { close: string; ts: string; rsi14: string | null; sma20: string | null; sma50: string | null; atr14: string | null } | null;
  news: ({ id: string; ts: string; headline: string; url: string | null; source: string } & NewsMark)[];
  next_earnings: { date: string; data: Record<string, unknown> } | null;
  next_dividend: { date: string; data: Record<string, unknown> } | null;
  errors: Record<string, string>;
  as_of: string;
}

export interface Mover {
  symbol: string;
  name: string;
  sector: string;
  currency: string;
  last: string;
  change_pct: string;
}

export interface SectorTile {
  sector: string;
  count: number;
  avg_change_pct: string;
  up: number;
  down: number;
  members: Mover[];
}

export interface MarketSnapshot {
  universe: string;
  label: string;
  /** null: a period of daily closes not computed yet */
  as_of: string | null;
  period?: "1d" | "1w" | "1m" | "ytd";
  total: number;
  covered: number;
  sectors: SectorTile[];
  gainers: Mover[];
  losers: Mover[];
  /** live: today's changes (batch calls); closes: the changes at the last close (database) */
  source?: "live" | "closes";
  /** the most traded of the last session (value: close × volume, own currency) */
  active?: (Mover & { traded: string | null })[];
}

export type DayChanges = Record<string, DayChange>;
