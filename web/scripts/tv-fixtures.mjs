/**
 * Heavy, realistic data for every TV screen (/api/tv-display/*): long portfolio and
 * strategy names, many rows, long Italian texts, big numbers. Used by tv-overflow.mjs to
 * check that nothing leaves the screen on the right or at the bottom.
 */
export const NOW = "2026-12-10T14:00:00Z";
const T = (min) => new Date(Date.parse(NOW) - min * 60_000).toISOString();

const LONG_PF = [
  "Campagna Dicembre Momentum Azioni USA ad alta capitalizzazione",
  "Portafoglio Reale Interactive Brokers Conto Principale Matteo",
  "Cripto Bilanciato Bitcoin Ethereum Solana con copertura",
  "Laboratorio Sperimentatore Strategie Notturne Gemelle",
  "Dividendi Europei Aristocratici e Utility Difensive",
  "Opzioni Coperte sul Nasdaq 100 a scadenza settimanale",
  "Swing Trading Small Cap Russell 2000 Tecnologia",
  "Obbligazionario Breve Termine Treasury e BTP Italia",
  "Materie Prime Oro Argento Rame e Petrolio Brent",
  "Reale Fineco Conto Trading Lungo Periodo ETF Mondo",
  "Settoriale Semiconduttori e Intelligenza Artificiale",
  "Mercati Emergenti Asia Pacifico ex Giappone",
];
const SYMS = ["AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA", "BRK.B", "JPM", "UNH", "XOM", "AVGO", "LLY", "COST", "NFLX", "AMD", "ASML.AS", "STLAM.MI", "ENEL.MI", "BTC-USD", "ETH-USD", "SOL-USD"];

export const selection = (screen) => ({
  screen,
  rotation: false,
  rotation_screens: [],
  interval_s: 30,
  version: 1,
  updated_at: NOW,
  screens: ["flow", "campaign", "health", "markets", "orders", "campaign_chart", "lab"],
  poll_s: 60,
  now: NOW,
  sound: { enabled: false, volume: 50, flows: false, quiet_start: null, quiet_end: null, tz: "Europe/Rome", quiet_now: false },
  sound_events: [],
  sound_cursor: "c1",
});

export const campaign = {
  screen: "campaign",
  now: NOW,
  campaign: { name: "Campagna d'inverno 2026: crescita aggressiva con controllo del rischio e gemelli senza agenti", start: "2026-11-23", end: "2027-02-28", day: 18, total_days: 98, state: "in_corso" },
  equity: { current_eur: "12345678.90", as_of: NOW, portfolios: 12 },
  goal: {
    label: "Obiettivo minimo di dicembre: +8% sul valore di partenza della campagna entro fine mese",
    name: "dicembre",
    status: "in_corso",
    start_eur: "11234567.89",
    current_eur: "12345678.90",
    target_eur: "12133333.33",
    pct: "9.89",
    target_pct: "8.00",
    period_start: "2026-11-30T23:00:00Z",
    period_end: "2026-12-31T23:00:00Z",
    as_of: NOW,
    expected_eur: "-123456.78",
  },
  portfolios: LONG_PF.map((name, i) => ({
    id: `p${i}`,
    name,
    code: `P${i}`,
    real: i === 1 || i === 9,
    equity_eur: String(987654.32 + i * 1111111.11),
    day_change_eur: String((i % 2 ? -1 : 1) * (12345.67 + i * 1000)),
    day_change_pct: String((i % 2 ? -1 : 1) * (1.23 + i / 10)),
    as_of: NOW,
  })),
  positions: Array.from({ length: 24 }, (_, i) => ({
    portfolio: LONG_PF[i % LONG_PF.length],
    real: i % 5 === 1,
    symbol: SYMS[i % SYMS.length],
    qty: String(12345 + i * 7),
    avg_price: String(12345.6789 + i),
    opened_at: T(60 * 24 * i),
    stop_price: i % 4 === 0 ? null : String(11111.11 + i),
    stop_type: i % 4 === 0 ? null : i % 4 === 1 ? "trailing_stop" : i % 4 === 2 ? "stop_limit" : "stop",
    trail_pct: i % 4 === 1 ? "7.5" : null,
    ...(i % 6 === 3 ? { label: `12 contr. ${SYMS[i % SYMS.length]} call 1.250 · 17/01/2027`, contracts: 12 } : {}),
  })),
  fills: Array.from({ length: 14 }, (_, i) => ({
    portfolio: LONG_PF[i % LONG_PF.length],
    real: i % 3 === 1,
    symbol: i % 4 === 0 ? `${SYMS[i]} 250117C01250000` : SYMS[i],
    side: i % 2 ? "sell" : "buy",
    qty: String(123456 + i),
    price: String(98765.4321 + i),
    at: T(i * 13),
  })),
  notes: [
    "I conti reali sono mostrati come gli altri ma non sono mai sommati nel valore totale della campagna",
    "Valori dei portafogli cripto aggiornati alle 14:55, gli altri all'ultima chiusura di Wall Street",
  ],
};

export const health = {
  screen: "health",
  now: NOW,
  status: "attenzione",
  checked_at: NOW,
  sections: [
    ["api", "Server e database principale"],
    ["broker", "Broker Interactive Brokers e Alpaca"],
    ["prezzi", "Fonti dei prezzi in tempo reale"],
    ["agenti", "Agenti di Paperclip e consumo"],
    ["backup", "Copie di sicurezza notturne"],
    ["neuro", "Sestante (Neurograph) previsioni"],
    ["lab", "Laboratorio e gabbia delle strategie"],
    ["tv", "Schermi TV e notifiche Telegram"],
  ].map(([key, label], i) => ({
    key,
    label,
    status: ["ok", "attenzione", "problema", "spento"][i % 4],
    summary:
      "Ultimo controllo riuscito alle 14:58; tre fonti su quattro rispondono, la quarta (Polygon.io) restituisce errori di limite di richieste da quarantacinque minuti e i prezzi arrivano in ritardo",
  })),
  nodes: Array.from({ length: 14 }, (_, i) => ({
    key: `n${i}`,
    label: `Connettore ${["Polygon.io", "Alpaca Markets", "Interactive Brokers TWS", "Sestante previsioni", "Telegram Bot"][i % 5]}`,
    kind: "conn",
    state: i % 3 === 0 ? "errore" : "attenzione",
    reason: "Nessuna risposta negli ultimi 12 minuti: l'ultima chiamata è andata in timeout dopo 30 secondi, il prossimo tentativo tra 2 minuti",
  })),
  alerts: {
    on: true,
    open: Array.from({ length: 9 }, (_, i) => ({
      title: `Portafoglio «${LONG_PF[i]}» senza stop su ${SYMS[i]} da più di due ore di contrattazione`,
      label: `al${i}`,
      level: i % 2 ? "problema" : "attenzione",
      since: T(30 + i * 17),
    })),
    recent: Array.from({ length: 22 }, (_, i) => ({
      label: `Risolto: la fonte dei prezzi «${["Polygon.io", "Alpaca", "Yahoo Finanza"][i % 3]}» è tornata a rispondere dopo ${i + 3} minuti di errori consecutivi sul flusso in tempo reale`,
      at: T(i * 23),
    })),
  },
};

export const markets = {
  screen: "markets",
  now: NOW,
  open: false,
  closed_note: "Mercati chiusi: valori dell'ultima chiusura di mercoledì 09/12/2026 alle 22:00 ora italiana",
  last_close_at: T(16 * 60),
  as_of: NOW,
  stale: false,
  indices: [
    ["Stati Uniti", "S&P 500 Indice Composito", "6012.5"],
    ["Stati Uniti", "Nasdaq 100 Tecnologico", "21234.56"],
    ["Stati Uniti", "Dow Jones Industrial Average", "44567.89"],
    ["Stati Uniti", "Russell 2000 Small Cap", "2345.67"],
    ["Europa", "FTSE MIB Borsa Italiana", "34567.89"],
    ["Europa", "DAX 40 Francoforte", "20123.45"],
    ["Europa", "Euro Stoxx 50", "4987.65"],
    ["Europa", "CAC 40 Parigi", "7345.12"],
    ["Asia", "Nikkei 225 Tokyo", "39876.54"],
    ["Asia", "Hang Seng Hong Kong", "19876.54"],
    ["Volatilità e tassi", "VIX Indice della paura", "17.85"],
    ["Volatilità e tassi", "Treasury USA a 10 anni", "4.215"],
    ["Volatilità e tassi", "BTP Italia a 10 anni", "3.456"],
    ["Materie prime", "Oro spot in dollari l'oncia", "2654.32"],
    ["Materie prime", "Petrolio Brent al barile", "73.21"],
    ["Materie prime", "Bitcoin in dollari", "101234.56"],
  ].map(([group, label, value], i) => ({ code: `I${i}`, label, group, value, change_pct: String((i % 2 ? -1 : 1) * (0.37 + i / 7)), unit: group === "Volatilità e tassi" && i > 10 ? "%" : "", decimals: 2, is_open: false, ts: NOW })),
  followed: SYMS.slice(0, 16).map((s, i) => ({ symbol: s, name: s, last: String(12345.67 + i * 1000), currency: "USD", change_pct: String((i % 2 ? -1 : 1) * (12.34 + i)) })),
  followed_more: 9,
  sectors: {
    universe: "SP500",
    label: "S&P 500 (480 titoli su 503 con un prezzo di oggi)",
    as_of: NOW,
    covered: 480,
    total: 503,
    tiles: [
      "Tecnologia dell'informazione",
      "Servizi di comunicazione",
      "Beni di consumo discrezionali",
      "Beni di consumo di prima necessità",
      "Sanità e farmaceutica",
      "Finanza e assicurazioni",
      "Industria e trasporti",
      "Energia e petrolio",
      "Materiali e chimica",
      "Immobiliare",
      "Servizi di pubblica utilità",
    ].map((sector, i) => ({ sector, count: 30 + i, avg_change_pct: String((i % 2 ? -1 : 1) * (0.5 + i / 3)), up: 123, down: 456 })),
  },
  notes: ["I titoli seguiti sono quelli in portafoglio e quelli in osservazione degli agenti con un prezzo di oggi"],
};

const order = (i) => ({
  id: `o${i}`,
  at: T(i * 7),
  portfolio: LONG_PF[i % LONG_PF.length],
  real: i % 4 === 1,
  symbol: i % 5 === 0 ? `${SYMS[i % SYMS.length]} 250117C01250000` : SYMS[i % SYMS.length],
  side: i % 2 ? "sell" : "buy",
  side_label: i % 2 ? "vendita" : "acquisto",
  type: "limit",
  qty: String(123456 + i),
  notional: null,
  limit_price: "12345.67",
  stop_price: null,
  status: ["filled", "rejected", "canceled", "accepted"][i % 4],
  status_label: ["eseguito", "respinto dal broker per margine insufficiente", "annullato", "in attesa di esecuzione"][i % 4],
  filled_qty: i % 4 === 0 ? String(123456 + i) : "0",
  avg_fill_price: i % 4 === 0 ? "12345.6789" : null,
  role: null,
  decision_id: i,
});

export const orders = {
  screen: "orders",
  now: NOW,
  day: "2026-12-10",
  today: true,
  decisions: Array.from({ length: 16 }, (_, i) => ({
    id: i,
    at: T(i * 9),
    agent: ["Portfolio Manager Principale", "Analista Tecnico Momentum", "Gestore del Rischio e degli Stop", "CEO Strategie del Laboratorio"][i % 4],
    portfolio: LONG_PF[i % LONG_PF.length],
    real: i % 4 === 1,
    kind: "proposal",
    kind_label: "proposta",
    action: i % 2 ? "vendita parziale" : "acquisto",
    symbols: i % 3 === 0 ? ["AAPL", "MSFT", "NVDA", "GOOGL", "AMZN"] : [SYMS[i % SYMS.length]],
    confidence: 72 + (i % 20),
    expected: { return_pct: "12.35", horizon_days: 15 },
    reason:
      "Rottura del massimo delle ultime venti sedute con volumi superiori del 180% alla media, conferma dal settore dei semiconduttori e previsione di Sestante favorevole nei prossimi cinque giorni di contrattazione",
    outcome: null,
    orders: [order(i), order(i + 1)],
  })),
  orders: Array.from({ length: 24 }, (_, i) => order(i)),
  fills: Array.from({ length: 24 }, (_, i) => ({
    portfolio: LONG_PF[i % LONG_PF.length],
    real: i % 3 === 1,
    symbol: i % 5 === 0 ? `${SYMS[i % SYMS.length]} 250117C01250000` : SYMS[i % SYMS.length],
    side: i % 2 ? "sell" : "buy",
    side_label: i % 2 ? "vendita" : "acquisto",
    qty: String(123456 + i),
    price: String(98765.4321 + i),
    at: T(i * 11),
    order_id: `o${i}`,
  })),
  notes: [],
};

const DAYS = Array.from({ length: 18 }, (_, i) => new Date(Date.UTC(2026, 10, 23 + i)).toISOString().slice(0, 10));
const START_AT = "2026-11-22T23:00:00Z";
const END_AT = "2027-02-28T23:00:00Z";
export const campaignChart = {
  screen: "campaign_chart",
  now: NOW,
  campaign: { name: campaign.campaign.name, start: "2026-11-23", end: "2027-02-28", day: 18, total_days: 98, state: "in_corso" },
  days: DAYS,
  total: DAYS.map((_, i) => String(11234567.89 + i * 61728.3 * (i % 3 ? 1 : -0.5))),
  start_at: START_AT,
  end_at: END_AT,
  day_ends: DAYS.map((d, i) => (i === DAYS.length - 1 ? NOW : `${d}T23:00:00Z`)),
  portfolios: LONG_PF.map((name, i) => ({
    id: `p${i}`,
    name,
    code: `P${i}`,
    real: i === 1 || i === 9,
    start_eur: String(900000 + i * 100000),
    values: DAYS.map((_, k) => String(900000 + i * 100000 + (i % 2 ? -1 : 1) * k * 4567.89)),
    twin:
      i % 3 === 0
        ? { id: `t${i}`, name: `Gemello di ${name}`, values: DAYS.map(() => null), start_eur: "900000", value_eur: "912345.67", change_pct: "-12.34", since: "2026-11-25T23:00:00Z", original_start_eur: "900000", original_change_pct: "23.45", note: null }
        : null,
    flows: [],
  })),
  goal: {
    label: campaign.goal.label,
    name: "dicembre",
    start_eur: "11234567.89",
    target_eur: "12133333.33",
    current_eur: "12345678.90",
    pct: "9.89",
    target_pct: "8.00",
    period_start: START_AT,
    period_end: END_AT,
    elapsed_pct: "20",
    pace: [
      { ts: START_AT, eur: "0" },
      { ts: NOW, eur: "345678.9" },
    ],
    expected_eur: "345678.9",
  },
  equity: { current_eur: "12345678.90", as_of: NOW, portfolios: 12 },
  notes: ["I conti reali sono mostrati a parte: denaro vero, mai sommato nel totale della campagna d'inverno"],
};

const run = (status, i) => ({
  status,
  metrics: status === "completed" ? { total_return_pct: "123.45", max_drawdown_pct: "23.4", trades: 1234, win_rate_pct: "56.7", sharpe: "1.87" } : null,
  reason: status === "failed" ? "ValueError: la serie dei prezzi di chiusura contiene valori mancanti nel periodo di prova finale (gennaio–marzo 2025) per 14 titoli" : null,
  i,
});
const strat = (i, status) => ({
  ref: `S-${1000 + i}`,
  status,
  description: "Inversione alla media sui titoli del Nasdaq 100 dopo tre giorni di ribasso consecutivo con filtro di volatilità e uscita a dieci giorni",
  over_cap: i % 2 === 0,
  criteria: { trading_days: 12, closed_trades: 6, net_pnl_eur: "1234.56", max_drawdown_pct: "3.0", live_mean_per_trade: null, holdout_mean_per_trade: null, live_vs_holdout: "0.8", met: { giorni: false, operazioni: false, netto: true, drawdown: true }, all_met: false, stale: false, reale_ready: false, nights_without_signals: 3 },
  development: run(i % 2 ? "failed" : "completed", i),
  holdout: run(i % 3 ? "completed" : "failed", i),
  nights_without_signals: 3,
  reason: "Il CEO l'ha scartata: rendimento inferiore al semplice acquisto e mantenimento dell'indice in tutti i periodi di prova, troppe operazioni in perdita",
});
export const lab = {
  screen: "lab",
  now: NOW,
  groups: [
    { key: "in_prova", count: 14, more: 11, items: Array.from({ length: 5 }, (_, i) => strat(i, "in_prova")) },
    { key: "attive", count: 9, more: 6, items: Array.from({ length: 5 }, (_, i) => strat(10 + i, i % 2 ? "new_reale" : "sperimentale")) },
    { key: "scartate", count: 37, more: 33, items: Array.from({ length: 6 }, (_, i) => strat(20 + i, "respinta")) },
  ],
  runs: Array.from({ length: 10 }, (_, i) => ({
    id: `r${i}`,
    ref: `S-${1000 + i}`,
    kind: i % 2 ? "holdout" : "development",
    status: ["completed", "failed", "running", "queued"][i % 4],
    at: T(i * 45),
    metrics: { total_return_pct: "123.45", max_drawdown_pct: "23.4", trades: 1234, win_rate_pct: "56.7", sharpe: "1.87" },
    reason: "ValueError: la serie dei prezzi di chiusura contiene valori mancanti nel periodo di prova finale per 14 titoli",
    lookahead: i % 5 === 1 ? "sbirciata" : null,
  })),
  night: {
    day: "2026-12-09",
    counts: { ok: 23, errore: 4, gabbia_ferma: 2 },
    items: Array.from({ length: 8 }, (_, i) => ({
      ref: `S-${1000 + i}`,
      status: i % 2 ? "errore" : "gabbia_ferma",
      message: "KeyError: 'adj_close' nel calcolo dei segnali della notte, la strategia non ha prodotto ordini per domani mattina",
    })),
  },
  next_night: "2026-12-10T21:40:00Z",
  night_running: false,
  cage: { status: "attenzione", summary: "Gabbia attiva da 3 giorni e 4 ore; memoria al 87%, due lavori lenti oltre il limite di quindici minuti", up: true, queued_jobs: 12 },
  slots_free: 2,
  slots: 10,
  laboratorio: { name: "Laboratorio Sperimentatore Strategie Notturne Gemelle", code: "LAB", equity_eur: "1234567.89", positions: 37 },
  guard: { threshold: 80, week_pct: 67.4, state: "pausa", since: T(120), stale: true, data_old: true, five_hour_threshold: 95, five_hour_pct: 97.2, five_hour_resets_at: T(-90), paused_for: "five_hour" },
  notes: ["Le strategie scartate restano consultabili nel portale, pagina Sperimentatore, con tutte le prove e le motivazioni del CEO"],
};

const FLOW_NODES = [
  ["paperclip", "Paperclip agenti", "agent", 0],
  ["pm", "Portfolio Manager Principale", "agent", 1],
  ["risk", "Gestore del Rischio", "agent", 1],
  ["mcp", "Server MCP SMTrading", "core", 2],
  ["db", "Database PostgreSQL", "store", 3],
  ["px", "Prezzi", "hub", 3],
  ["ds", "Fonti dati", "hub", 3],
  ["broker", "Broker Interactive Brokers", "broker", 4],
];
export const flow = {
  screen: "flow",
  now: NOW,
  window: 1,
  map: {
    nodes: FLOW_NODES.map(([key, label, kind, column]) => ({ key, label, kind, column, description: label })),
    links: [
      ["paperclip", "pm"],
      ["paperclip", "risk"],
      ["pm", "mcp"],
      ["risk", "mcp"],
      ["mcp", "db"],
      ["mcp", "px"],
      ["mcp", "ds"],
      ["mcp", "broker"],
    ],
  },
  summary: { links: {}, nodes: {}, head: { calls_per_min: 12345.6, orders_today: 98765, errors_window: 1234, mcp_latency_ms: 12345 } },
  health: { checked_at: NOW, nodes: {} },
  events: [],
  cursor: "c1",
  agents: { available: false, states: {} },
};

export const SCREENS = { campaign, health, markets, orders, campaign_chart: campaignChart, lab, flow };
