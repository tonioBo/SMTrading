// «Schermo TV» (backend smtrading.tv: GET/POST /api/tv…, GET /api/tv-display/…).
// Timestamps are ISO strings, decimals strings.

import type {
  FlowEvent,
  FlowHealth,
  FlowMap,
  FlowSummary,
  LabCriteria,
} from "@/api/types";

export type TvScreenKey =
  | "flow"
  | "campaign"
  | "health"
  | "markets"
  | "orders"
  | "campaign_chart"
  | "lab";
export type TvPairingState =
  "idle" | "waiting" | "ok" | "refused" | "timeout" | "error";

export interface Tv {
  id: string;
  name: string;
  host: string;
  model: string | null;
  paired: boolean;
  paired_at: string | null;
  pairing: {
    state: TvPairingState;
    message: string | null;
    started_at: string | null;
  };
  last_used_at: string | null;
  last_ok: boolean | null;
  last_message: string | null;
  revoked_at: string | null;
  created_at: string;
}

export interface TvSound {
  enabled: boolean;
  volume: number;
  /** the Flow screen's soft tick for each flow (on by default; under `enabled` and the quiet hours) */
  flows?: boolean;
  quiet_start: string | null;
  quiet_end: string | null;
  tz: string;
  quiet_now: boolean;
}

/** GET /api/tv: the user's own area */
export interface TvArea {
  screens: { key: TvScreenKey; label: string }[];
  tvs: Tv[];
  display: {
    screen: TvScreenKey;
    rotation: boolean;
    /** the screens the rotation goes through (default: every allowed one) */
    rotation_screens: TvScreenKey[];
    interval_s: number;
    version: number;
    updated_at: string;
    portal_url: string | null;
  };
  sound: TvSound;
  /** `url` null with `reason`: why there is no address to show (e.g. the portal address is
   * not https: the TV's session cookie needs it) */
  link: {
    active: boolean;
    created_at: string | null;
    url: string | null;
    reason?: string | null;
  };
  portal_url_detected: string | null;
  can_discover: boolean;
  suggested_subnet: string | null;
  interval: { min: number; max: number };
  network_note: string;
}

export type TvPower = "on" | "standby" | "unreachable" | "not_samsung";

export interface TvSendResult {
  ok: boolean;
  message: string;
  url: string;
  powered_on: boolean;
  app_id: string | null;
  confirmed: boolean;
  /** the TV opened its browser on its own last page (a model that ignores the URL) */
  last_page?: boolean;
  /** `<portal host>/tv`: what to type in the TV browser (then «Abbina con codice») */
  short_url?: string | null;
}

/** POST /api/tv-display/code: the code the TV page shows, and its own poll id */
export interface TvPairCode {
  poll_id: string;
  code: string;
  expires_in_s: number;
  poll_s: number;
}

export type TvPairState = "pending" | "claimed" | "expired";

export interface TvDisplayPatch {
  screen?: TvScreenKey;
  rotation?: boolean;
  rotation_screens?: TvScreenKey[];
  interval_s?: number;
  portal_url?: string;
  sound_enabled?: boolean;
  sound_flows?: boolean;
  sound_volume?: number;
  quiet_start?: string | null;
  quiet_end?: string | null;
}

export interface TvDiscovered {
  host: string;
  name: string;
  model: string | null;
  resolution: string | null;
  mac: string | null;
  power: "on" | "standby";
}

export interface TvAdminItem {
  id: string;
  user_id: string;
  user_email: string;
  name: string;
  host: string;
  model: string | null;
  paired: boolean;
  paired_at: string | null;
  last_used_at: string | null;
  last_ok: boolean | null;
  revoked_at: string | null;
  revoked_by: string | null;
  created_at: string;
}

// ---- the TV pages (display link)

export type TvSoundKind =
  | "fill_buy"
  | "fill_sell"
  | "stop"
  | "target"
  | "health_bad"
  | "health_ok"
  | "order_rejected"
  | "cash_movement"
  | "news_grave"
  | "risk_halt";

export interface TvSoundEvent {
  id: string;
  kind: TvSoundKind;
  side?: "buy" | "sell";
  symbol?: string;
  label?: string;
  at: string;
}

export interface TvSelection {
  screen: TvScreenKey;
  rotation: boolean;
  /** the screens the rotation goes through; `screens` (all allowed) for the remote's arrows */
  rotation_screens: TvScreenKey[];
  interval_s: number;
  version: number;
  updated_at: string;
  screens: TvScreenKey[];
  poll_s: number;
  now: string;
  sound: TvSound;
  sound_events: TvSoundEvent[];
  sound_cursor: string;
}

export interface TvFlowData {
  screen: "flow";
  now: string;
  /** the summary's minutes (the screen asks the portal page's default, 1) */
  window: number;
  /** the portal page's map, agent ↔ agent links included */
  map: FlowMap;
  summary: FlowSummary;
  health: FlowHealth;
  /** the database's events since `after`, with the Paperclip runs and exchanges between
   * agents of the last 15 minutes (the river drops the ids it has seen) */
  events: FlowEvent[];
  cursor: string;
  /** the agents' Paperclip status (their rings), like the portal page */
  agents: { available: boolean; states: Record<string, string> };
}

export interface TvCampaignData {
  screen: "campaign";
  now: string;
  campaign: {
    name: string;
    start: string;
    end: string;
    day: number;
    total_days: number;
    state: "prima" | "in_corso" | "conclusa";
  } | null;
  equity: { current_eur: string; as_of: string; portfolios: number } | null;
  goal: {
    label: string;
    name: string;
    status: string;
    start_eur: string;
    current_eur: string;
    target_eur: string;
    pct: string;
    target_pct: string;
    period_start: string;
    period_end: string;
    as_of: string;
    /** owner 11/12: the period's deposits minus withdrawals and the gain net of them
     * (absent from older servers; null: a currency without a rate) */
    flows_eur?: string | null;
    change_eur?: string | null;
    /** a min goal: the expected gain in € from its start today (the pace; absent from
     * older servers) */
    expected_eur?: string | null;
  } | null;
  /** `real`: a real-money portfolio, shown like the others, never summed (owner 08/12;
   * absent from older servers) */
  portfolios: {
    id: string;
    name: string;
    code: string;
    real?: boolean;
    equity_eur: string | null;
    day_change_eur: string | null;
    day_change_pct: string | null;
    as_of: string | null;
  }[];
  positions: {
    portfolio: string;
    real?: boolean;
    symbol: string;
    qty: string;
    avg_price: string;
    opened_at: string;
    stop_price: string | null;
    stop_type: "stop" | "stop_limit" | "trailing_stop" | null;
    trail_pct: string | null;
    /** an option: «2 contr. AAPL call 150 · 17/01» and its contracts (missing otherwise) */
    label?: string;
    contracts?: number;
  }[];
  fills: {
    portfolio: string;
    real?: boolean;
    symbol: string;
    side: "buy" | "sell";
    qty: string;
    price: string;
    at: string;
  }[];
  notes: string[];
}

export type TvStatus = "ok" | "attenzione" | "problema";

export interface TvHealthData {
  screen: "health";
  now: string;
  status: TvStatus;
  checked_at: string;
  sections: {
    key: string;
    label: string;
    status: TvStatus | "spento";
    summary: string;
  }[];
  nodes: {
    key: string;
    label: string;
    kind: string;
    state: "ok" | "attenzione" | "errore" | "sconosciuto";
    reason: string;
  }[];
  alerts: {
    on: boolean;
    open: { title: string; label: string; level: string; since: string }[];
    recent: { label: string; at: string }[];
  };
}

export interface TvMarketsData {
  screen: "markets";
  now: string;
  /** a market of the bar other than crypto is open */
  open: boolean;
  /** «Mercati chiusi: valori dell'ultima chiusura del 27/11» (null when open) */
  closed_note: string | null;
  last_close_at: string | null;
  as_of: string | null;
  stale: boolean;
  indices: {
    code: string;
    label: string;
    group: string;
    value: string | null;
    change_pct: string | null;
    unit: string;
    decimals: number;
    is_open: boolean | null;
    ts: string | null;
  }[];
  followed: {
    symbol: string;
    name: string;
    last: string;
    currency: string;
    change_pct: string;
  }[];
  followed_more: number;
  sectors: {
    universe: string;
    label: string;
    as_of: string | null;
    covered: number;
    total: number;
    tiles: {
      sector: string;
      count: number;
      avg_change_pct: string;
      up: number;
      down: number;
    }[];
  } | null;
  notes: string[];
}

export interface TvOrder {
  id: string;
  at: string;
  portfolio: string | null;
  /** on a real-money portfolio (absent from older servers) */
  real?: boolean;
  symbol: string;
  side: "buy" | "sell";
  side_label: string;
  type: string;
  qty: string | null;
  notional: string | null;
  limit_price: string | null;
  stop_price: string | null;
  status: string;
  status_label: string;
  filled_qty: string;
  avg_fill_price: string | null;
  role: string | null;
  decision_id: number | null;
  /** an option order: its qty in contracts (missing otherwise) */
  contracts?: number;
}

export interface TvOrdersData {
  screen: "orders";
  now: string;
  /** the day shown (ISO date): today, or the last day with decisions or orders */
  day: string;
  today: boolean;
  decisions: {
    id: number;
    at: string;
    agent: string;
    portfolio: string | null;
    real?: boolean;
    kind: string;
    kind_label: string;
    action: string;
    symbols: string[];
    confidence: number | null;
    expected: {
      return_pct: string | number | null;
      horizon_days: number | null;
    } | null;
    reason: string | null;
    outcome: string | null;
    orders: TvOrder[];
  }[];
  orders: TvOrder[];
  fills: {
    portfolio: string;
    real?: boolean;
    symbol: string;
    side: "buy" | "sell";
    side_label: string;
    qty: string;
    price: string;
    at: string;
    order_id: string;
  }[];
  notes: string[];
}

/** «Gemelli senza agenti»: the twin of a campaign portfolio (the approved rules alone,
 * outside the totals), day by day like its original */
export interface TvChartTwin {
  id: string;
  name: string;
  values: (string | null)[];
  start_eur: string | null;
  value_eur: string | null;
  /** both changes are from the twin's start (`since`), when it got the original's value */
  change_pct: string | null;
  since?: string | null;
  original_start_eur?: string | null;
  original_change_pct: string | null;
  note: string | null;
}

export interface TvCampaignChartData {
  screen: "campaign_chart";
  now: string;
  campaign: {
    name: string;
    start: string;
    end: string;
    day: number;
    total_days: number;
    state: "prima" | "in_corso" | "conclusa";
  };
  /** ISO dates from the start to today (or the end) */
  days: string[];
  /** the total value each day (null before any value) */
  total: (string | null)[];
  /** owner 09/12: only real accounts listed, `total` is their sum */
  total_real?: boolean;
  /** each portfolio: `start_eur` its value at the campaign start (the last before it);
   * `flows` its deposits and withdrawals after its first point, in € (absent from older
   * servers, null: a currency without a rate): out of the real accounts' gain */
  portfolios: {
    id: string;
    name: string;
    code: string | null;
    values: (string | null)[];
    start_eur?: string | null;
    twin?: TvChartTwin | null;
    real?: boolean;
    flows?: { ts: string; eur: string }[] | null;
  }[];
  goal: {
    label: string;
    start_eur: string;
    target_eur: string;
    current_eur: string | null;
    pct: string | null;
    target_pct: string;
    /** the fields below are absent from older servers */
    /** the period's deposits minus withdrawals and the change net of them (the goal's) */
    flows_eur?: string | null;
    change_eur?: string | null;
    name?: string;
    /** the instants of the local midnights opening and closing the goal's period */
    period_start?: string;
    period_end?: string;
    elapsed_pct?: string;
    /** a min goal: the expected gain in € from its start, at each midnight and now */
    pace?: { ts: string; eur: string }[];
    expected_eur?: string | null;
  } | null;
  equity: { current_eur: string; as_of: string; portfolios: number } | null;
  notes: string[];
  /** the campaign's local midnights (start, the day after the end) and the instant of each
   * day's value (its end; now for today); absent from older servers */
  start_at?: string;
  end_at?: string;
  day_ends?: string[];
}

/** a lab run in short on the TV: the key metrics only, a failure's reason in one line */
export interface TvLabRun {
  status: string;
  metrics: Record<string, string | number> | null;
  reason: string | null;
}

export interface TvLabStrategy {
  ref: string;
  /** in_prova | sperimentale | new | new_reale | respinta | ritirata */
  status: string;
  description: string | null;
  over_cap: boolean;
  criteria: LabCriteria | null;
  development: TvLabRun | null;
  holdout: TvLabRun | null;
  nights_without_signals: number;
  /** the CEO's last decision on it, one line */
  reason: string | null;
}

/** `GET /api/tv-display/lab`: «Sperimentatore», the Laboratorio at a glance (read only) */
export interface TvLabData {
  screen: "lab";
  now: string;
  groups: {
    key: "in_prova" | "attive" | "scartate";
    count: number;
    more: number;
    items: TvLabStrategy[];
  }[];
  /** the newest trials, newest first */
  runs: {
    id: string;
    ref: string | null;
    kind: string | null;
    status: string;
    at: string;
    metrics: Record<string, string | number> | null;
    reason: string | null;
    lookahead: string | null;
  }[];
  night: {
    day: string;
    counts: { ok: number; errore: number; gabbia_ferma: number };
    items: { ref: string; status: string; message: string | null }[];
  } | null;
  next_night: string;
  night_running: boolean;
  cage: {
    status: string | null;
    summary: string | null;
    up: boolean | null;
    queued_jobs: number | null;
  };
  slots_free: number;
  slots: number;
  laboratorio: {
    name: string;
    code: string | null;
    equity_eur: string | null;
    positions: number;
  } | null;
  /** the trials, one hidden portfolio per strategy in trial (owner 12/12); absent from an older server */
  prove?: {
    aperte: number;
    capitale_eur: string;
    totale_eur: string;
    items: {
      ref: string;
      equity_eur: string | null;
      finita_at: string | null;
      motivo: string | null;
      linea: { day: string; equity_eur: string }[];
    }[];
  };
  /** the usage guard (`lab.guard`): state null = never reported; stale = the guard silent for an hour; data_old = the
   * usage older than 30 minutes. Optional: absent from a server older than the guard. */
  guard?: {
    threshold: number;
    week_pct: number | null;
    state: "attiva" | "pausa" | "spenta" | null;
    since: string | null;
    stale: boolean;
    data_old: boolean;
    /** the 5-hour window (optional: absent from a server older than the 5-hour threshold) */
    five_hour_threshold?: number;
    five_hour_pct?: number | null;
    five_hour_resets_at?: string | null;
    paused_for?: "week" | "five_hour" | null;
  };
  notes: string[];
}
