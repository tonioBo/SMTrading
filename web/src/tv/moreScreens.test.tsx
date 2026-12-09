import { render, screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it } from "vitest";
import type { TvCampaignChartData, TvCampaignData, TvMarketsData, TvOrdersData } from "@/api/tvTypes";
import { CampaignChartScreen, changeBg, MarketsScreen, OrdersScreen, SECTOR_TILES_MAX } from "@/tv/moreScreens";
import { CampaignScreen } from "@/tv/screens";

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

const START_AT = "2026-11-22T23:00:00Z";
const END_AT = "2026-12-22T23:00:00Z";

const chart = (over: Partial<TvCampaignChartData> = {}): TvCampaignChartData => ({
  screen: "campaign_chart",
  now: NOW,
  campaign: { name: "Sfida", start: "2026-11-23", end: "2026-12-22", day: 6, total_days: 30, state: "in_corso" },
  days: ["2026-11-23", "2026-11-24", "2026-11-25"],
  total: ["10000", "10100", "10250"],
  start_at: START_AT,
  end_at: END_AT,
  day_ends: ["2026-11-23T23:00:00Z", "2026-11-24T23:00:00Z", NOW],
  portfolios: [
    { id: "p1", name: "Azioni", code: "AZ", start_eur: "6000", values: ["6000", "6100", "6200"] },
    { id: "p2", name: "Cripto", code: "CR", start_eur: null, values: [null, "4000", "4050"] },
  ],
  goal: {
    label: "+10% in 30 giorni",
    name: "mese",
    start_eur: "10000",
    target_eur: "11000",
    current_eur: "10250",
    pct: "2.5",
    target_pct: "10",
    period_start: START_AT,
    period_end: END_AT,
    elapsed_pct: "20",
    pace: [
      { ts: START_AT, eur: "0" },
      { ts: NOW, eur: "200" },
    ],
    expected_eur: "200",
  },
  equity: { current_eur: "10250", as_of: NOW, portfolios: 2 },
  notes: [],
  ...over,
});

let body: TvMarketsData | TvOrdersData | TvCampaignChartData | TvCampaignData | null = null;
const server = setupServer(
  http.get("*/api/tv-display/markets", () => HttpResponse.json(body)),
  http.get("*/api/tv-display/orders", () => HttpResponse.json(body)),
  http.get("*/api/tv-display/campaign_chart", () => HttpResponse.json(body)),
  http.get("*/api/tv-display/campaign", () => HttpResponse.json(body)),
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

  it("an option order in contracts, not in the ledger's 100 per contract", async () => {
    const opt = { ...order, id: "o9", symbol: "AAPL270115C00200000", qty: "200", filled_qty: "0", status: "pending", status_label: "in attesa", avg_fill_price: null, contracts: 2 };
    body = orders({ orders: [opt], decisions: [], fills: [] });
    render(<OrdersScreen />);
    expect(await screen.findByText("2 contr. AAPL270115C00200000 · in attesa")).toBeInTheDocument();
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

describe("the real-money portfolios (owner 08/12: shown like the others, never summed)", () => {
  it("«Ordini ed esecuzioni»: a real-money decision, order and fill marked REALE", async () => {
    const real = { ...order, id: "o2", portfolio: "Reale Italia", real: true, decision_id: 8 };
    const base = orders();
    body = orders({
      decisions: [{ ...base.decisions[0], id: 8, portfolio: "Reale Italia", real: true, orders: [real] }, base.decisions[0]],
      orders: [real, order],
      fills: [{ ...base.fills[0], portfolio: "Reale Italia", order_id: "o2", real: true }, base.fills[0]],
    });
    render(<OrdersScreen />);
    await screen.findByRole("status", { name: "Giorno mostrato" });
    // one tag on the decision, one on the order, one on the fill; none on the others
    expect(screen.getAllByTestId("tv-real")).toHaveLength(3);
    expect(screen.getAllByTestId("tv-real")[0]).toHaveTextContent("REALE");
  });

  it("«Andamento della campagna»: the real-money portfolio out of the Totale and of the ranking, in «Conti reali»", async () => {
    const base = chart();
    body = chart({ portfolios: [...base.portfolios, { id: "r1", name: "Reale Italia", code: "RIT", start_eur: "500", values: ["500", "510", "520"], real: true }] });
    render(<CampaignChartScreen />);
    expect(await screen.findByTestId("tv-trend-headline")).toHaveTextContent("Totale:+250,00 € (+2,50%)");
    expect(screen.getAllByTestId("tv-rank-row").map((r) => within(r).getByText(/Azioni|Cripto|Reale/).textContent)).toEqual(["Azioni", "Cripto"]);
    const real = screen.getByRole("list", { name: "Conti reali" });
    expect(within(real).getAllByTestId("tv-real-row")).toHaveLength(1);
    expect(within(real).getByTestId("tv-real-row")).toHaveTextContent("Reale Italia+20,00 €+4,00%");
    expect(screen.getByTestId("tv-real-section")).toHaveTextContent("non sommati nel totale");
  });

  it("«Campagna»: the real-money portfolio, its position and its fill marked REALE", async () => {
    const campaign: TvCampaignData = {
      screen: "campaign",
      now: NOW,
      campaign: null,
      equity: { current_eur: "10250", as_of: NOW, portfolios: 2 },
      goal: null,
      portfolios: [
        { id: "p1", name: "Azioni", code: "AZ", real: false, equity_eur: "6200", day_change_eur: "10", day_change_pct: "0.16", as_of: NOW },
        { id: "r1", name: "Reale Italia", code: "RIT", real: true, equity_eur: "520", day_change_eur: "10", day_change_pct: "1.96", as_of: NOW },
      ],
      positions: [{ portfolio: "Reale Italia", real: true, symbol: "ENI.MI", qty: "10", avg_price: "14.2", opened_at: NOW, stop_price: null, stop_type: null, trail_pct: null }],
      fills: [{ portfolio: "Reale Italia", real: true, symbol: "ENI.MI", side: "buy", qty: "10", price: "14.2", at: NOW }],
      notes: [],
    } as TvCampaignData;
    body = campaign;
    render(<CampaignScreen />);
    expect(await screen.findByText("Reale Italia", { selector: "li span" })).toBeInTheDocument();
    expect(screen.getAllByTestId("tv-real")).toHaveLength(3);
    expect(screen.getByText("Azioni").closest("li")).not.toHaveTextContent("REALE");
  });
});

describe("«Campagna» with an option", () => {
  it("shows an option position by its label in contracts", async () => {
    body = {
      screen: "campaign", now: NOW, campaign: null, equity: { current_eur: "10000", as_of: NOW, portfolios: 1 }, goal: null,
      portfolios: [{ id: "p1", name: "Opzioni prova", code: "OP", real: false, equity_eur: "10000", day_change_eur: "0", day_change_pct: "0", as_of: NOW }],
      positions: [{ portfolio: "Opzioni prova", real: false, symbol: "AAPL270115C00150000", qty: "200", avg_price: "4.2", opened_at: NOW, stop_price: null, stop_type: null, trail_pct: null, label: "2 contr. AAPL call 150 · 15/01", contracts: 2 }],
      fills: [],
      notes: [],
    } as TvCampaignData;
    render(<CampaignScreen />);
    expect(await screen.findByText("2 contr. AAPL call 150 · 15/01")).toBeInTheDocument();
    expect(screen.queryByText("AAPL270115C00150000")).toBeNull();
  });
});

describe("«Andamento della campagna»", () => {
  it("the Totale gain in € since the start, the goal's pace dashed, AVANTI today, the portfolios ranked", async () => {
    body = chart();
    const { container } = render(<CampaignChartScreen />);
    expect(await screen.findByRole("img", { name: "Guadagno del totale in euro dal 23/11, con la linea dell'obiettivo" })).toBeInTheDocument();
    expect(screen.getByTestId("tv-trend-headline")).toHaveTextContent("Totale:+250,00 € (+2,50%)dal 23/11 · giorno 6 di 30");
    // 10% × 20% elapsed = 2% (200 €) expected; gained 250 €
    expect(screen.getByTestId("tv-trend-goal")).toHaveTextContent("Obiettivo oggi: +2,00% (+200,00 €) → AVANTI di 50,00 €");
    for (const key of ["gain", "goal", "zero"]) expect(container.querySelector(`[data-line="${key}"]`)).not.toBeNull();
    expect(container.querySelector('path[data-line="gain"]')?.getAttribute("d")).toMatch(/^M/);
    expect(container.querySelector('path[data-line="goal"]')?.getAttribute("stroke-dasharray")).toBe("20 14");
    const rows = screen.getAllByTestId("tv-rank-row");
    expect(rows.map((r) => within(r).getByText(/Azioni|Cripto/).textContent)).toEqual(["Azioni", "Cripto"]);
    expect(rows[0]).toHaveTextContent("+200,00 €+3,33%");
    expect(rows[1]).toHaveTextContent("+50,00 €+1,25%");
    expect(screen.getByRole("region", { name: "Portafogli dal 23/11" })).toBeInTheDocument();
    expect(screen.getByText("valore totale 10.250,00 €")).toBeInTheDocument();
  });

  it("behind the pace and below zero: INDIETRO, the losing portfolio's bar left of the axis", async () => {
    body = chart({
      portfolios: [
        { id: "p1", name: "Azioni", code: "AZ", start_eur: "6000", values: ["6000", "5900", "5800"] },
        { id: "p2", name: "Cripto", code: "CR", start_eur: "4000", values: ["4000", "4000", "4100"] },
      ],
      goal: { ...chart().goal!, current_eur: "9900", pct: "-1" },
    });
    render(<CampaignChartScreen />);
    expect(await screen.findByTestId("tv-trend-headline")).toHaveTextContent("Totale:-100,00 € (-1,00%)");
    expect(screen.getByTestId("tv-trend-goal")).toHaveTextContent("INDIETRO di 300,00 €");
    const bars = screen.getAllByTestId("tv-rank-bar");
    // Cripto +100 first; the axis at 200 / 300 = 66.67%: Azioni −200 ends there
    expect(bars[0].style.left).toBe(`${(200 / 300) * 100}%`);
    expect(Number.parseFloat(bars[1].style.left) + Number.parseFloat(bars[1].style.width)).toBeCloseTo((200 / 300) * 100, 6);
  });

  it("each portfolio with its twin without agents: both changes under its bar", async () => {
    const twin = { id: "t1", name: "Gemello · Azioni", values: [null, "6000", "5990"], start_eur: "6000", value_eur: "5990", change_pct: "-0.17", original_start_eur: "6100", original_change_pct: "1.64", since: "2026-11-24T21:00:00Z", note: null };
    body = chart({ portfolios: [{ ...chart().portfolios[0], twin }, { ...chart().portfolios[1], twin: null }] });
    render(<CampaignChartScreen />);
    expect(await screen.findByTestId("tv-rank-twin")).toHaveTextContent("gemello senza agenti -0,17% · con agenti +1,64% dal 24/11");
    expect(screen.getAllByTestId("tv-rank-twin")).toHaveLength(1);
    expect(screen.getByText(/gemello senza agenti: parte dal valore del suo originale/)).toBeInTheDocument();
    // the total stays the portfolios' own (no twin in it)
    expect(screen.getByTestId("tv-trend-headline")).toHaveTextContent("+250,00 €");
  });

  it("only real accounts (owner 09/12): the headline and the line are theirs, «Conti reali»", async () => {
    body = chart({ portfolios: chart().portfolios.map((p) => ({ ...p, real: true })), total_real: true });
    render(<CampaignChartScreen />);
    expect(await screen.findByTestId("tv-trend-headline")).toHaveTextContent("Conti reali:+250,00 €");
    expect(screen.getByText("Guadagno dei conti reali")).toBeInTheDocument();
    expect(screen.getAllByTestId("tv-rank-row")).toHaveLength(2);
  });

  it("the real accounts net of deposits (owner 09/12): a deposit is not a gain, as on the dashboard", async () => {
    const ports = chart().portfolios.map((p) => ({ ...p, real: true, flows: [] as { ts: string; eur: string }[] }));
    ports[0] = { ...ports[0], flows: [{ ts: chart().day_ends![1], eur: "160.00" }] };
    body = chart({ portfolios: ports, total_real: true });
    render(<CampaignChartScreen />);
    // +250 € of which 160 € deposited
    expect(await screen.findByTestId("tv-trend-headline")).toHaveTextContent("Conti reali:+90,00 € (+0,90%)");
    const rows = screen.getAllByTestId("tv-rank-row");
    expect(rows.map((r) => within(r).getByText(/Azioni|Cripto/).textContent)).toEqual(["Cripto", "Azioni"]);
    expect(rows[1]).toHaveTextContent("+40,00 €");
  });

  it("a real account beside the counted ones: ranked apart net of its deposits", async () => {
    body = chart({ portfolios: [...chart().portfolios, { id: "r1", name: "Reale Italia", code: "RIT", start_eur: "500", values: ["500", "510", "520"], real: true, flows: [{ ts: chart().day_ends![1], eur: "15.00" }] }] });
    render(<CampaignChartScreen />);
    const real = await screen.findByRole("list", { name: "Conti reali" });
    expect(within(real).getByTestId("tv-real-row")).toHaveTextContent("Reale Italia+5,00 €+1,00%");
    expect(screen.getByTestId("tv-trend-headline")).toHaveTextContent("Totale:+250,00 €");
  });

  it("an older server (no instants, no pace): the gain from the first values, no goal line", async () => {
    const old = chart({ start_at: undefined, end_at: undefined, day_ends: undefined });
    body = { ...old, portfolios: old.portfolios.map((p) => ({ ...p, start_eur: undefined })), goal:{ label: "+10%", start_eur: "10000", target_eur: "11000", current_eur: "10250", pct: "2.5", target_pct: "10" } };
    const { container } = render(<CampaignChartScreen />);
    expect(await screen.findByTestId("tv-trend-headline")).toHaveTextContent("+250,00 €");
    expect(screen.queryByTestId("tv-trend-goal")).toBeNull();
    expect(container.querySelector('[data-line="goal"]')).toBeNull();
  });

  it("before the start: no chart, says when it starts", async () => {
    body = chart({ campaign: { name: "Sfida", start: "2026-12-01", end: "2026-12-30", day: 0, total_days: 30, state: "prima" }, days: [], total: [], day_ends: [], portfolios: [], goal: null, equity: null, notes: ["Valore dei portafogli non ancora disponibile: nessuna rilevazione."] });
    render(<CampaignChartScreen />);
    expect(await screen.findByText("La campagna inizia il 01/12")).toBeInTheDocument();
    expect(screen.queryByRole("img")).not.toBeInTheDocument();
    expect(screen.getByText("Nessun portafoglio con valori")).toBeInTheDocument();
    expect(screen.getByText(/non ancora disponibile/)).toBeInTheDocument();
  });
});
