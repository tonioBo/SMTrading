import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import type { LabOverview, LabStrategy } from "@/api/types";
import { commonHandlers } from "@/test/handlers";
import { renderApp } from "@/test/render";
import { criteriaView, metricsList, metricsText, shortReason } from "@/lib/lab";

vi.mock("@/lib/ws", async (orig) => ({
  ...(await orig<typeof import("@/lib/ws")>()),
  useLiveSocket: () => ({ socket: null, status: "open" }),
}));

const SHA = "a".repeat(64);
const base: LabStrategy = {
  ref: "LAB-1",
  status: "in_prova",
  active: false,
  over_cap: false,
  since: null,
  description: "Compra i titoli che salgono da tre giorni di fila",
  universe: ["AAPL", "MSFT"],
  sets: ["bars_1d", "news"],
  macro_series: [],
  warmup_days: 50,
  stop_pct: "5",
  sha256: SHA,
  created_at: "2026-12-01T10:00:00Z",
  last_backtest_id: "b1",
  holdout_backtest_id: null,
  criteria: null,
  last_signals_day: null,
  nights_without_signals: 0,
  development: { backtest_id: "b1", kind: "sviluppo", status: "completed", from_date: "2022-01-03", to_date: "2025-11-28", metrics: { total_return_pct: "4.2", max_drawdown_pct: "3.1", trades: 12, win_rate_pct: "58" }, error: null },
  holdout: null,
  promoted_at: null,
  retired_at: null,
  reason: null,
  signals_day: null,
  signals: [],
};

const TRACEBACK = [
  "Traceback (most recent call last):",
  '  File "/cage/runner.py", line 88, in run',
  "    out = strategy.signals(data)",
  '  File "/cage/strategy.py", line 14, in signals',
  "    ratio = up / down",
  "ZeroDivisionError: division by zero",
].join("\n");

const DATA: LabOverview = {
  strategies: [
    base,
    {
      ...base,
      ref: "LAB-2",
      status: "sperimentale",
      active: true,
      since: "2026-11-10T09:00:00Z",
      description: "Compra dopo un calo forte e vende al rimbalzo",
      reason: "fuori campione buono",
      criteria: {
        trading_days: 12,
        closed_trades: 6,
        net_pnl_eur: "84",
        max_drawdown_pct: "3",
        live_mean_per_trade: "14",
        holdout_mean_per_trade: "17.5",
        live_vs_holdout: null,
        met: { giorni: false, operazioni: false, netto: true, drawdown: true, vivo_vs_storico: false },
        all_met: false,
        stale: false,
        reale_ready: false,
        nights_without_signals: 0,
      },
      signals_day: "2026-12-04",
      signals: [{ symbol: "AAPL", signal: "buy" }, { symbol: "MSFT", signal: "hold" }],
    },
    { ...base, ref: "LAB-3", status: "new", promoted_at: "2026-12-02T09:00:00Z", description: "Segue la forza del settore" },
    {
      ...base,
      ref: "LAB-6",
      status: "respinta",
      description: "Media mobile con rapporto rialzi/ribassi",
      development: { backtest_id: "b7", kind: "sviluppo", status: "failed", from_date: "2022-01-03", to_date: "2025-11-28", metrics: null, error: TRACEBACK },
    },
    { ...base, ref: "LAB-4", status: "ritirata", retired_at: "2026-12-03T09:00:00Z", reason: "due notti senza segnali", description: "Rottura dei massimi con volume" },
  ],
  slots_free: 4,
  recent_runs: [
    { backtest_id: "b8", lab_ref: "LAB-3", kind: "sviluppo", status: "failed", from_date: "2022-01-03", to_date: "2025-11-28", created_at: "2026-12-06T08:40:00Z", finished_at: "2026-12-06T08:41:00Z", metrics: null, error: TRACEBACK, lookahead: "errore" },
    { backtest_id: "b9", lab_ref: "LAB-5", kind: "sviluppo", status: "failed", from_date: "2022-01-03", to_date: "2025-11-28", created_at: "2026-12-05T08:00:00Z", finished_at: "2026-12-05T08:10:00Z", metrics: null, error: "Il segnale di AAPL del 03/02/2024 cambia quando si aggiungono i dati successivi: la strategia usa informazioni future.", lookahead: "sbirciata" },
    { backtest_id: "b1", lab_ref: "LAB-1", kind: "sviluppo", status: "completed", from_date: "2022-01-03", to_date: "2025-11-28", created_at: "2026-12-01T10:00:00Z", finished_at: "2026-12-01T10:20:00Z", metrics: { total_return_pct: "4.2", max_drawdown_pct: "3.1", trades: 12, sharpe: "1.234", exposure_pct: "41.5", cagr_pct: "1.1" }, error: null, lookahead: null },
  ],
  nights: [
    { ref: "LAB-2", day: "2026-12-04", status: "gabbia_ferma", message: "gabbia ferma: strategia non eseguita" },
    { ref: "LAB-2", day: "2026-12-03", status: "ok", message: null },
  ],
  laboratorio: {
    portfolio_id: "p-lab",
    name: "Laboratorio",
    code: "LAB",
    equity_eur: "20084.00",
    cash_eur: "16100.00",
    positions: [{ symbol: "AAPL", qty: "20", avg_price: "190", mark: "199.2", currency: "USD", market_value_eur: "3984.00", unrealized_pnl_eur: "84.00", stale: false }],
  },
  prove: {
    aperte: 1,
    capitale_eur: "4000",
    totale_eur: "4120.50",
    items: [
      { ref: "LAB-2", portfolio_id: "p-t2", name: "Laboratorio · LAB-2", iniziata_at: "2026-12-12T09:00:00+00:00", finita_at: null, motivo: null, archiviata: false, equity_eur: "4120.50", cash_eur: "3000", positions: 1, linea: [{ day: "2026-12-12", equity_eur: "4000" }, { day: "2026-12-13", equity_eur: "4120.50" }] },
      { ref: "LAB-4", portfolio_id: "p-t4", name: "Laboratorio · LAB-4", iniziata_at: "2026-10-01T09:00:00+00:00", finita_at: "2026-12-10T09:00:00+00:00", motivo: "stallo", archiviata: true, equity_eur: "3890", cash_eur: "3890", positions: 0, linea: [] },
    ],
  },
  consumption: { attempts_this_month: 7, runs_today: 3 },
  cage: { up: false, queued_jobs: 1, last_night: "2026-12-04", last_error: { ref: "LAB-2", day: "2026-12-02", message: "ZeroDivisionError" } },
  guard: {
    threshold: 75, threshold_min: 30, threshold_max: 100, five_hour_threshold: 95, five_hour_threshold_min: 50, five_hour_threshold_max: 100, week_pct: 77.4, week_resets_at: "2026-12-11T09:00:00+00:00",
    five_hour_pct: null, five_hour_resets_at: null, fetched_at: null, data_age_min: 10, data_old: false, state: "pausa",
    since: "2026-12-07T20:40:00+00:00", reason: "settimana 77% ≥ 75%", paused_for: "week", checked_at: null, stale: false,
  },
};

const CODE = "def signals(data):\n    return {s: ['hold'] * len(data.days(s)) for s in data.universe}\n";
let codeReads = 0;
const writes: string[] = [];
const server = setupServer(
  http.get("*/api/auth/me", () => HttpResponse.json({ email: "v@example.com", role: "viewer", totp_enabled: false })),
  http.get("*/api/kill-switch", () => HttpResponse.json({ on: false })),
  http.get("*/api/lab", () => HttpResponse.json(DATA)),
  http.get("*/api/lab/:ref/code", ({ params }) => {
    codeReads += 1;
    return HttpResponse.json({ ref: params.ref, sha256: SHA, code: CODE });
  }),
  http.all("*/api/lab*", ({ request }) => {
    writes.push(request.method);
    return new HttpResponse(null, { status: 405 });
  }),
  ...commonHandlers,
);
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => {
  server.resetHandlers();
  codeReads = 0;
});
afterAll(() => server.close());

describe("Sperimentatore", () => {
  it("renders the five sections and the portfolio and cage summary", async () => {
    renderApp("/sperimentatore");
    expect(await screen.findByRole("heading", { name: "Sperimentatore", level: 1 })).toBeInTheDocument();
    const names = ["In prova", "In Laboratorio", "Promosse «new»", "Ritirate", "Prove nei portafogli nascosti", "Vecchio Laboratorio condiviso", "Consumo e gabbia"];
    for (const name of names) expect(await screen.findByRole("region", { name })).toBeInTheDocument();
    expect(screen.getAllByRole("region").map((r) => r.getAttribute("aria-label"))).toEqual(names);
    const trial = screen.getByRole("region", { name: "In prova" });
    expect(within(trial).getByRole("listitem", { name: "LAB-1" })).toHaveTextContent("in prova");
    const runs = within(trial).getByRole("list", { name: "Ultime prove" });
    expect(runs).toHaveTextContent("guarda il futuro");
    expect(runs).toHaveTextContent("usa informazioni future");
    expect(runs).toHaveTextContent("rendimento +4,2%");
    expect(within(screen.getByRole("region", { name: "Promosse «new»" })).getByText("LAB-3")).toBeInTheDocument();
    const retired = screen.getByRole("region", { name: "Ritirate" });
    expect(within(retired).getByText("ritirata")).toBeInTheDocument();
    const trials = screen.getByRole("region", { name: "Prove nei portafogli nascosti" });
    expect(trials).toHaveTextContent("4.120,50 €");
    expect(within(trials).getByRole("link", { name: "Laboratorio · LAB-2" })).toHaveAttribute("href", "/portafogli/p-t2");
    expect(within(trials).getByRole("img", { name: "Andamento di LAB-2" })).toBeInTheDocument();
    expect(trials).toHaveTextContent("60 giorni di borsa senza i criteri · archiviato");
    expect(screen.getByRole("region", { name: "In Laboratorio" })).toHaveTextContent("portafoglio nascosto di 4.000 €");
    const lab = screen.getByRole("region", { name: "Vecchio Laboratorio condiviso" });
    expect(lab).toHaveTextContent("20.084,00 €");
    expect(within(lab).getByRole("link", { name: "Apri Laboratorio (LAB)" })).toHaveAttribute("href", "/portafogli/p-lab");
    const cage = screen.getByRole("region", { name: "Consumo e gabbia" });
    expect(cage).toHaveTextContent("Tentativi del mese7");
    expect(cage).toHaveTextContent("4 di 5");
    expect(cage).toHaveTextContent("ferma");
    expect(within(cage).getByRole("list", { name: "Ultime notti" })).toHaveTextContent("gabbia ferma");
    const guard = screen.getByRole("group", { name: "Consumo dell'abbonamento" });
    expect(guard).toHaveTextContent("77%");
    expect(guard).toHaveTextContent("Settimana: si ferma oltre il 75%"); // a viewer: read only
    expect(guard).toHaveTextContent("5 ore: si ferma oltre il 95%");
    expect(guard).toHaveTextContent("in pausa per consumo dal 07/12 21:40");
    // nothing on the page writes
    expect(screen.queryByRole("button", { name: /^(promuovi|ritira|approva|elimina|salva)\b/i })).not.toBeInTheDocument();
    expect(writes).toEqual([]);
  });

  it("every trial is a compact row, collapsed by default", async () => {
    renderApp("/sperimentatore");
    const runs = await screen.findByRole("list", { name: "Ultime prove" });
    const rows = within(runs).getAllByRole("listitem");
    expect(rows).toHaveLength(3);
    for (const row of rows) expect(within(row).getByRole("button")).toHaveAttribute("aria-expanded", "false");
    // a failed trial: the one-line reason, not the whole traceback
    const failed = rows[0];
    expect(failed).toHaveTextContent("LAB-3");
    expect(failed).toHaveTextContent("prova sullo storico");
    expect(failed).toHaveTextContent("respinta");
    expect(failed).toHaveTextContent("ZeroDivisionError: division by zero");
    expect(failed).not.toHaveTextContent("Traceback");
    expect(failed).not.toHaveTextContent("strategy.py");
    expect(within(failed).queryByLabelText(/^Errore completo/)).not.toBeInTheDocument();
    // a completed trial: the key metrics only
    const done = rows[2];
    expect(done).toHaveTextContent("completata");
    expect(done).toHaveTextContent("rendimento +4,2%");
    expect(done).toHaveTextContent("perdita massima 3,1%");
    expect(done).toHaveTextContent("12 operazioni");
    expect(done).not.toHaveTextContent("esposizione");
  });

  it("expands a failed trial to the full error, and closes it again", async () => {
    const user = userEvent.setup();
    renderApp("/sperimentatore");
    const runs = await screen.findByRole("list", { name: "Ultime prove" });
    const failed = within(runs).getAllByRole("listitem")[0];
    const toggle = within(failed).getByRole("button");
    await user.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    const full = within(failed).getByLabelText("Errore completo LAB-3");
    expect(full.tagName).toBe("PRE");
    expect(full.textContent).toBe(TRACEBACK);
    expect(failed).toHaveTextContent("03/01/2022 – 28/11/2025");
    // the other rows stay closed
    for (const row of within(runs).getAllByRole("listitem").slice(1)) expect(within(row).getByRole("button")).toHaveAttribute("aria-expanded", "false");
    await user.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(within(failed).queryByLabelText("Errore completo LAB-3")).not.toBeInTheDocument();
  });

  it("expands a completed trial to every metric, by keyboard too", async () => {
    const user = userEvent.setup();
    renderApp("/sperimentatore");
    const runs = await screen.findByRole("list", { name: "Ultime prove" });
    const done = within(runs).getAllByRole("listitem")[2];
    within(done).getByRole("button").focus();
    await user.keyboard("{Enter}");
    expect(within(done).getByRole("button")).toHaveAttribute("aria-expanded", "true");
    const metrics = within(done).getByLabelText("Metriche LAB-1");
    expect(metrics).toHaveTextContent("Sharpe1,23");
    expect(metrics).toHaveTextContent("esposizione41,5%");
    expect(metrics).toHaveTextContent("rendimento annuo+1,1%");
  });

  it("a rejected strategy shows the reason in one line, the full error on demand", async () => {
    const user = userEvent.setup();
    renderApp("/sperimentatore");
    const item = await screen.findByRole("listitem", { name: "LAB-6" });
    await user.click(within(item).getByRole("button", { name: /LAB-6/ }));
    expect(item).toHaveTextContent("ZeroDivisionError: division by zero");
    expect(item).not.toHaveTextContent("Traceback");
    const more = within(item).getByRole("button", { name: "Mostra l'errore completo" });
    expect(more).toHaveAttribute("aria-expanded", "false");
    await user.click(more);
    expect(more).toHaveAttribute("aria-expanded", "true");
    expect(within(item).getByLabelText("Errore completo LAB-6").textContent).toBe(TRACEBACK);
  });

  it("shows criteria as n/m", async () => {
    renderApp("/sperimentatore");
    const crit = await screen.findByRole("list", { name: "Criteri LAB-2" });
    expect(crit).toHaveTextContent("12/20 giorni");
    expect(crit).toHaveTextContent("6/10 operazioni");
    expect(crit).toHaveTextContent("netto +2,1%");
    expect(crit).toHaveTextContent("drawdown 3,0%/10%");
    expect(crit).toHaveTextContent("vivo/storico — (servono 10 operazioni)");
  });

  it("opens a strategy: signals of the night and the read-only code with its SHA-256", async () => {
    const user = userEvent.setup();
    renderApp("/sperimentatore");
    const item = await screen.findByRole("listitem", { name: "LAB-2" });
    await user.click(within(item).getByRole("button", { name: /LAB-2/ }));
    expect(within(item).getByLabelText("Segnali LAB-2")).toHaveTextContent("AAPL compra");
    expect(item).toHaveTextContent("fuori campione buono");
    expect(item).toHaveTextContent(`impronta ${SHA}`);
    expect(codeReads).toBe(0); // read only when shown
    await user.click(within(item).getByRole("button", { name: "Mostra il codice" }));
    const pre = await within(item).findByLabelText("Codice LAB-2");
    expect(pre.tagName).toBe("PRE");
    expect(pre).toHaveTextContent("def signals(data):");
    expect(codeReads).toBe(1);
  });

  it("menu has Sperimentatore in the «Strategie e ricerca» group, for a viewer too", async () => {
    renderApp("/sperimentatore");
    const nav = await screen.findByRole("navigation", { name: "Navigazione principale" });
    const group = within(nav).getAllByRole("group").find((g) => g.getAttribute("aria-label") === "Strategie e ricerca")!;
    expect(within(group).getByRole("link", { name: "Sperimentatore" })).toHaveAttribute("href", "/sperimentatore");
  });
});

describe("Sperimentatore helpers", () => {
  it("criteria all met: every bar green and full", () => {
    const c = criteriaView({
      trading_days: 25, closed_trades: 12, net_pnl_eur: "200", max_drawdown_pct: "2.5", live_mean_per_trade: "16", holdout_mean_per_trade: "20",
      live_vs_holdout: "0.8", met: { giorni: true, operazioni: true, netto: true, drawdown: true, vivo_vs_storico: true }, all_met: true, stale: false, reale_ready: false, nights_without_signals: 0,
    });
    expect(c.map((x) => x.text)).toEqual(["25/20 giorni", "12/10 operazioni", "netto +5,0%", "drawdown 2,5%/10%", "vivo/storico 0,80"]);
    expect(c.every((x) => x.met)).toBe(true);
    expect(c[0].fill).toBe(1);
  });

  it("short reason: the last line of a traceback, the first of anything else, cut", () => {
    expect(shortReason(TRACEBACK)).toBe("ZeroDivisionError: division by zero");
    expect(shortReason("STRATEGY_ERROR: name 'x' is not defined\nmore")).toBe("name 'x' is not defined");
    expect(shortReason("  \n")).toBe("");
    const long = shortReason("x".repeat(500));
    expect(long.length).toBe(140);
    expect(long.endsWith("…")).toBe(true);
  });

  it("every metric with its label", () => {
    expect(metricsList(null)).toEqual([]);
    expect(metricsList({ total_return_pct: "4.2", trades: 3, session_closes: 2, odd_key: "7" })).toEqual([
      { key: "total_return_pct", label: "rendimento", value: "+4,2%" },
      { key: "trades", label: "operazioni", value: "3" },
      { key: "session_closes", label: "chiusure a fine seduta", value: "2" },
      { key: "odd_key", label: "odd_key", value: "7" },
    ]);
  });

  it("metrics in words", () => {
    expect(metricsText(null)).toBe("nessuna metrica");
    expect(metricsText({ total_return_pct: "-1.25", trades: 1 })).toBe("rendimento -1,3% · 1 operazione");
  });
});
