/** The option chain of the portal (GET /api/options/..., spec opzioni §11). */
export interface OptionExpiry {
  date: string;
  dte: number;
}

export interface OptionSide {
  symbol: string;
  bid: string | null;
  ask: string | null;
  mid: string | null;
  spread_pct: string | null;
  last: string | null;
  iv: string | null;
  delta: string | null;
  gamma: string | null;
  theta: string | null;
  vega: string | null;
  rho: string | null;
  /** "alpaca", or "calcolate" (Black-Scholes, display only) */
  greeks_source: string | null;
  open_interest: number | null;
  itm: boolean | null;
  standard: boolean;
  tradable: boolean;
  indicative: boolean;
}

export interface OptionChainRow {
  strike: string;
  call: OptionSide | null;
  put: OptionSide | null;
}

export interface OptionChainData {
  underlying: string;
  expiry: string;
  dte: number;
  spot: string | null;
  feed: string;
  indicative: boolean;
  rows: OptionChainRow[];
}

/** A contract picked on the chain, for the order form's option mode. */
export interface OptionPick {
  symbol: string;
  underlying: string;
  right: "call" | "put";
  strike: string;
  expiry: string;
  dte: number;
  bid: string | null;
  ask: string | null;
  spread_pct: string | null;
  indicative: boolean;
}
