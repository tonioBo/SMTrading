import { screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import type { RicercaCandidata, RicercaOverview } from "@/api/types";
import { commonHandlers } from "@/test/handlers";
import { renderApp } from "@/test/render";

vi.mock("@/lib/ws", async (orig) => ({
  ...(await orig<typeof import("@/lib/ws")>()),
  useLiveSocket: () => ({ socket: null, status: "open" }),
}));

const cand: RicercaCandidata = {
  ref: "RIC-3",
  nome: "RSI 2 sotto 10 su AAPL, MSFT",
  descrizione: "Messa a punto di STR-9 (rsi_reversion): periodo 14 → 2",
  stato: "in_attesa",
  motivo: null,
  strategia: "rsi_reversion",
  params: { period: 2 },
  simboli: ["AAPL", "MSFT"],
  valuta: "USD",
  genitore_ref: "STR-9",
  notte: "2026-12-14",
  metriche: {
    oos: { cagr_pct: "9.43", sharpe: "1.32", max_drawdown_pct: "8.1" },
    oos_parametri: { cagr_pct: "14.8", sharpe: "1.9", max_drawdown_pct: "7.0" }, // chosen on the whole history: not shown
    finestre_positive: "5/6",
    genitore_oos: { cagr_pct: "4.1", sharpe: "0.71" },
    compra_tieni_oos: { cagr_pct: "6.2", sharpe: "0.65" },
  },
  controlli: { plateau: true },
  dsr: 0.97,
  criteri: null,
  portafoglio: null,
  in_attesa_dal: "2026-12-15T05:00:00Z",
  in_prova_dal: null,
  proposta_at: null,
  approvata_at: null,
  reale_dal: null,
  chiusa_at: null,
};

const trial: RicercaCandidata = {
  ...cand,
  ref: "RIC-1",
  nome: "Rottura 20 giorni",
  stato: "in_prova",
  genitore_ref: null,
  metriche: { oos: { cagr_pct: "3.1", sharpe: "0.9" }, finestre_positive: "4/6", compra_tieni_oos: null },
  portafoglio: { id: "p-1", name: "Ricerca · Rottura 20 giorni" },
  in_prova_dal: "2026-12-01T05:00:00Z",
  criteri: {
    trading_days: 9, closed_trades: 4, net_pnl_eur: "35.2", max_drawdown_pct: "1.2", live_mean_per_trade: "8.8",
    holdout_mean_per_trade: "6", live_vs_holdout: null, met: { giorni: false, operazioni: false, netto: true, drawdown: true, vivo_vs_storico: false },
    all_met: false, stale: false, reale_ready: false, nights_without_signals: 0,
  },
};

const DATA: RicercaOverview = {
  notti: [{
    notte: "2026-12-14", stato: "completata", inizio: "2026-12-14T21:30:00Z", fine: "2026-12-15T05:20:00Z", famiglie: 210,
    combinazioni: 41280, candidate: 2, scartate: 190, secondi: 28200, processi: 4,
    avvisi: ["controlli forse troppo larghi: 12 candidate in una notte"],
  }],
  candidate: [cand, trial],
  attesa: [cand],
  in_prova: [trial],
  non_funziona: [{
    chiave: "mp|donchian_breakout|AAPL", nome: "Donchian su AAPL", tipo: "messa_a_punto", strategia: "donchian_breakout",
    simboli: ["AAPL"], motivo: "2 finestre su 6 positive", quando: "2026-12-14T23:10:00Z", prove_totali: 54,
    suggerita_da: null, nota: null, ultima_notte: "2026-12-14",
  }],
  suggerite: [],
  soglie: { max_in_prova: 6, min_dsr: 0.95 },
};

let data: RicercaOverview = DATA;
const server = setupServer(
  http.get("*/api/auth/me", () => HttpResponse.json({ email: "v@example.com", role: "viewer", totp_enabled: false })),
  http.get("*/api/kill-switch", () => HttpResponse.json({ on: false })),
  http.get("*/api/ricerca", () => HttpResponse.json(data)),
  ...commonHandlers,
);
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => {
  server.resetHandlers();
  data = DATA;
});
afterAll(() => server.close());

describe("RicercaNotturna", () => {
  it("renders the nights, the candidates, the test portfolios and the «non funziona» list", async () => {
    renderApp("/ricerca-notturna");
    expect(await screen.findByRole("heading", { name: "Ricerca notturna", level: 1 })).toBeInTheDocument();
    const nights = await screen.findByRole("region", { name: "Ultime notti" });
    expect(within(nights).getByText(/41\.280 combinazioni/)).toBeInTheDocument();
    expect(within(nights).getByText(/7 h 50 min/)).toBeInTheDocument();
    expect(within(nights).getByText(/controlli forse troppo larghi/)).toBeInTheDocument();
    const cands = screen.getByRole("region", { name: "Candidate" });
    expect(within(cands).getByText(/fuori campione \+9,4%\/anno/)).toBeInTheDocument();
    expect(within(cands).getByText(/5 finestre su 6 positive/)).toBeInTheDocument();
    expect(within(cands).getByText(/STR-9: \+4,1%\/anno/)).toBeInTheDocument();
    expect(within(cands).getByText(/compra e tieni: \+6,2%\/anno/)).toBeInTheDocument();
    const live = screen.getByRole("region", { name: "In prova" });
    expect(within(live).getByRole("link", { name: "Ricerca · Rottura 20 giorni" })).toHaveAttribute("href", "/portafogli/p-1");
    expect(within(live).getByText(/9 giorni su 20/)).toBeInTheDocument();
    const wait = screen.getByRole("region", { name: "Lista d'attesa" });
    expect(within(wait).getByText("RIC-3")).toBeInTheDocument();
    const dead = screen.getByRole("region", { name: "Non funziona" });
    expect(within(dead).getByText("Donchian su AAPL")).toBeInTheDocument();
    expect(within(dead).getByText("2 finestre su 6 positive")).toBeInTheDocument();
  });

  it("says so before the first night", async () => {
    data = { ...DATA, notti: [], candidate: [], attesa: [], in_prova: [], non_funziona: [] };
    renderApp("/ricerca-notturna");
    expect(await screen.findByText("Nessuna notte ancora")).toBeInTheDocument();
  });
});
