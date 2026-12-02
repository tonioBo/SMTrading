import { render, screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it } from "vitest";
import type { TvCampaignChartData, TvMarketsData, TvOrdersData } from "@/api/tvTypes";
import { CampaignChartScreen, changeBg, MarketsScreen, OrdersScreen, SECTOR_TILES_MAX } from "@/tv/moreScreens";

const NOW = "2026-11-28T14:00:00Z";

const markets = (over: Partial<TvMarketsData> = {}): TvMarketsData => ({
  screen: "markets",
  now: NOW,
  open: true,
  closed_note: null,
  last_close_at: null,
  as_of: NOW,
  stale: false,
  indices: [
    { code: "SPX", label: "S&P 500", group: "Stati Uniti", value: "6012.5", change_pct: "0.85", unit: "", decimals: 2, is_open: true, ts: NOW },
    { code: "TNX", label: "Treasury 10 anni", group: "Volatilità e tassi", value: "4.215", change_pct: "-1.20", unit: "%", decimals: 3, is_open: true, ts: NOW },
  ],
  followed: [{ symbol: "AAPL", name: "Apple", last: "231.4", currency: "USD", change_pct: "1.50" }],
  followed_more: 0,
  sectors: { universe: "SP500", label: "S&P 500", as_of: NOW, covered: 480, total: 503, tiles: [{ sector: "Tecnologia", count: 70, avg_change_pct: "1.10", up: 50, down: 20 }] },
  notes: [],
  ...over,
});

const order = { id: "o1", at: "2026-11-28T13:30:00Z", portfolio: "Campagna", symbol: "AAPL", side: "buy" as const, side_label: "acquisto", type: "market", qty: "2", notional: null, limit_price: null, stop_price: null, status: "filled", status_label: "eseguito", filled_qty: "2", avg_fill_price: "230.10", role: null, decision_id: 7 };

const orders = (over: Partial<TvOrdersData> = {}): TvOrdersData => ({
  screen: "orders",
  now: NOW,
  day: "2026-11-28",
  today: true,
  decisions: [
    { id: 7, at: "2026-11-28T13:29:00Z", agent: "Portfolio Manager", portfolio: "Campagna", kind: "proposal", kind_label: "proposta", action: "acquisto", symbols: ["AAPL"], confidence: 72, expected: { return_pct: "3.5", horizon_days: 5 }, reason: "Rottura del massimo", outcome: null, orders: [order] },
  ],
  orders: [order],
  fills: [{ portfolio: "Campagna", symbol: "AAPL", side: "buy", side_label: "acquisto", qty: "2", price: "230.10", at: "2026-11-28T13:30:05Z", order_id: "o1" }],
  notes: [],
  ...over,
});

const chart = (over: Partial<TvCampaignChartData> = {}): TvCampaignChartData => ({
  screen: "campaign_chart",
  now: NOW,
  campaign: { name: "Sfida", start: "2026-11-23", end: "2026-12-22", day: 6, total_days: 30, state: "in_corso" },
  days: ["2026-11-23", "2026-11-24", "2026-11-25"],
  total: ["10000", "10100", "10250.5"],
  portfolios: [
    { id: "p1", name: "Azioni", code: "AZ", values: ["6000", "6100", "6200"] },
    { id: "p2", name: "Cripto", code: "CR", values: [null, "4000", "4050.5"] },
  ],
  goal: { label: "+10% in 30 giorni", start_eur: "10000", target_eur: "11000", current_eur: "10250.5", pct: "2.5", target_pct: "10" },
  equity: { current_eur: "10250.5", as_of: NOW, portfolios: 2 },
  notes: [],
  ...over,
});

let body: TvMarketsData | TvOrdersData | TvCampaignChartData | null = null;
const server = setupServer(
  http.get("*/api/tv-display/markets", () => HttpResponse.json(body)),
  http.get("*/api/tv-display/orders", () => HttpResponse.json(body)),
  http.get("*/api/tv-display/campaign_chart", () => HttpResponse.json(body)),
);
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());

describe("«Mercati di oggi»", () => {
  it("open markets: indices, followed titles, the sector map", async () => {
    body = markets();
    render(<MarketsScreen />);
    expect(await screen.findByRole("status", { name: "Stato dei mercati" })).toHaveTextContent("Mercati aperti");
    expect(screen.getByText("S&P 500", { selector: "span" })).toBeInTheDocument();
    expect(screen.getByText("6.012,50")).toBeInTheDocument();
    expect(screen.getByText("4,215%")).toBeInTheDocument();
    expect(screen.getByText("-1,20%")).toBeInTheDocument();
    expect(screen.getByText("AAPL")).toBeInTheDocument();
    const map = screen.getByRole("list", { name: "Mappa dei settori" });
    expect(within(map).getByText("Tecnologia")).toBeInTheDocument();
    expect(within(map).getByText("+1,10%")).toBeInTheDocument();
  });

  it("closed markets: the last close, said clearly; nothing to show", async () => {
    body = markets({ open: false, closed_note: "Mercati chiusi: valori dell'ultima chiusura del 27/11", indices: [], followed: [], sectors: null, notes: ["Mappa dei settori non disponibile in questo momento."] });
    render(<MarketsScreen />);
    expect(await screen.findByRole("status", { name: "Stato dei mercati" })).toHaveTextContent("Mercati chiusi: valori dell'ultima chiusura del 27/11");
    expect(screen.getByText("Indici non disponibili")).toBeInTheDocument();
    expect(screen.getByText(/Nessun titolo in portafoglio/)).toBeInTheDocument();
    expect(screen.getByText("Mappa dei settori non disponibile")).toBeInTheDocument();
  });

  it("a large map stays within the screen: at most 12 tiles", async () => {
    const tiles = Array.from({ length: 16 }, (_, i) => ({ sector: `Settore ${i}`, count: 100 - i, avg_change_pct: "0.5", up: 1, down: 1 }));
    body = markets({ sectors: { universe: "ALL", label: "Tutto il catalogo", as_of: NOW, covered: 1600, total: 1600, tiles } });
    render(<MarketsScreen />);
    const map = await screen.findByRole("list", { name: "Mappa dei settori" });
    expect(within(map).getAllByRole("listitem")).toHaveLength(SECTOR_TILES_MAX);
    expect(within(map).queryByText("Settore 12")).toBeNull();
  });

  it("the tile colour follows the change", () => {
    expect(changeBg("0")).toBe("rgb(60,66,88)");
    expect(changeBg("5")).toBe("rgb(22,150,98)");
    expect(changeBg("-3")).toBe("rgb(196,44,72)");
    expect(changeBg(null)).toBe("rgb(60,66,88)");
  });
});

describe("«Ordini ed esecuzioni»", () => {
  it("today's decisions with confidence, expected result, reason and their order", async () => {
    body = orders();
    render(<OrdersScreen />);
    expect(await screen.findByRole("status", { name: "Giorno mostrato" })).toHaveTextContent("Oggi");
    expect(screen.getByText("fiducia 72%")).toBeInTheDocument();
    expect(screen.getByText("atteso +3,5% in 5 giorni")).toBeInTheDocument();
    expect(screen.getByText("Rottura del massimo")).toBeInTheDocument();
    expect(screen.getAllByText(/2 AAPL · eseguito a 230,10/).length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("2 × 230,10")).toBeInTheDocument();
  });

  it("nothing today: the previous trading day, said; empty lists", async () => {
    body = orders({ today: false, day: "2026-11-27", decisions: [], orders: [], fills: [] });
    render(<OrdersScreen />);
    expect(await screen.findByRole("status", { name: "Giorno mostrato" })).toHaveTextContent("Oggi ancora nulla: ultimi del 27/11");
    expect(screen.getByText("Nessuna decisione")).toBeInTheDocument();
    expect(screen.getByText("Nessun ordine")).toBeInTheDocument();
    expect(screen.getByText("Nessuna esecuzione")).toBeInTheDocument();
  });
});

describe("«Andamento della campagna»", () => {
  it("the total towards the goal and the portfolios compared", async () => {
    body = chart();
    const { container } = render(<CampaignChartScreen />);
    expect(await screen.findByRole("img", { name: "Andamento del valore totale" })).toBeInTheDocument();
    expect(screen.getByText("10.250,50 €")).toBeInTheDocument();
    expect(screen.getByText("+2,50% su +10,00%")).toBeInTheDocument();
    expect(screen.getByText("giorno 6 di 30")).toBeInTheDocument();
    for (const key of ["total", "target", "path", "p1", "p2"]) {
      expect(container.querySelector(`path[data-line="${key}"]`)?.getAttribute("d")).toMatch(/^M/);
    }
    // a day without a value is a gap, not a zero
    expect(container.querySelector('path[data-line="p2"]')?.getAttribute("d")?.match(/M/g)).toHaveLength(1);
    expect(screen.getByRole("img", { name: /Portafogli a confronto/ })).toBeInTheDocument();
    expect(screen.getByText("Azioni")).toBeInTheDocument();
    expect(screen.getByText("4.050,50 €")).toBeInTheDocument();
  });

  it("each portfolio beside its twin without agents: dashed line, legend in whole euros", async () => {
    const twin = { id: "t1", name: "Gemello · Azioni", values: [null, "6000", "5990"], start_eur: "6000", value_eur: "5990", change_pct: "-0.17", original_start_eur: "6100", original_change_pct: "1.64", since: "2026-11-24T21:00:00Z", note: null };
    body = chart({ portfolios: [{ id: "p1", name: "Azioni", code: "AZ", values: ["6000", "6100", "6200"], twin }, { id: "p2", name: "Cripto", code: "CR", values: [null, "4000", "4050.5"], twin: null }] });
    const { container } = render(<CampaignChartScreen />);
    await screen.findByRole("img", { name: /Portafogli a confronto/ });
    const line = container.querySelector('path[data-line="twin-p1"]');
    expect(line?.getAttribute("d")).toMatch(/^M/);
    expect(line?.getAttribute("stroke-dasharray")).toBe("18 12");
    expect(container.querySelector('path[data-line="twin-p2"]')).toBeNull();
    const row = screen.getByText("Azioni").closest("li")!;
    expect(row).toHaveTextContent("Azioni6.200 € · gemello 5.990 €");
    expect(screen.getByText("Cripto").closest("li")).toHaveTextContent("Cripto4.051 €");
    expect(screen.getByText(/gemello senza agenti: parte dal valore del suo originale/)).toBeInTheDocument();
    // the total stays the portfolios' own (no twin in it)
    expect(screen.getByText("10.250,50 €")).toBeInTheDocument();
  });

  it("before the start: no chart, says when it starts", async () => {
    body = chart({ campaign: { name: "Sfida", start: "2026-12-01", end: "2026-12-30", day: 0, total_days: 30, state: "prima" }, days: [], total: [], portfolios: [], goal: null, equity: null, notes: ["Valore dei portafogli non ancora disponibile: nessuna rilevazione."] });
    render(<CampaignChartScreen />);
    expect(await screen.findByText("La campagna inizia il 01/12")).toBeInTheDocument();
    expect(screen.queryByRole("img", { name: "Andamento del valore totale" })).not.toBeInTheDocument();
    expect(screen.getByText("Nessun portafoglio con valori")).toBeInTheDocument();
    expect(screen.getByText(/non ancora disponibile/)).toBeInTheDocument();
  });
});
