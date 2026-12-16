import { screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import type { Dashboard, GoalProgress } from "@/api/types";
import { renderApp } from "@/test/render";
import { commonHandlers } from "@/test/handlers";
import { planciaHandlers, UMORE } from "@/test/plancia";

vi.mock("@/lib/ws", async (orig) => ({
  ...(await orig<typeof import("@/lib/ws")>()),
  useLiveSocket: () => ({ socket: null, status: "open" }),
}));

/** «Plancia» (owner 12/12, proposal A): the PC strip, «Conti reali» beside «Andamento», the systems' tiles. */

const real: Dashboard = {
  total_equity_eur: "0",
  day_pnl_eur: "0",
  day_pnl_pct: null,
  portfolios: [
    { id: "eu", name: "Portafoglio Reale Europa", status: "active", mode: "reale", broker_kind: "etoro_live", mode_label: "🔴 eToro · reale", equity_eur: "679.03", day_pnl_eur: "1.5", day_pnl_pct: "0.2", stale_symbols: [], error: null, real: true },
    { id: "us", name: "Portafoglio Reale USA", status: "active", mode: "reale", broker_kind: "t212_live", mode_label: "🔴 Trading 212 · reale", equity_eur: "604.11", day_pnl_eur: "-2", day_pnl_pct: "-0.3", stale_symbols: [], error: null, real: true },
  ],
  real_money: [
    { id: "eu", name: "Portafoglio Reale Europa", equity_eur: "679.03" },
    { id: "us", name: "Portafoglio Reale USA", equity_eur: "604.11" },
  ],
  real_equity_eur: "1283.14",
  real_day_pnl_eur: "-0.5",
  real_day_pnl_pct: "-0.04",
  modes: { simulazione: 0, paper: 0, reale: 2 },
  mode_counts: [{ label: "🔴 eToro · reale", count: 2, live: true }],
  connectors: [],
  margin_alerts: [],
  kill_switch: false,
  worker_heartbeat_age_s: 5,
  held_symbols: ["XDWH.DE", "PGR", "MSI"],
};

const position = (portfolio_id: string, symbol: string) => ({
  portfolio_id, portfolio_name: portfolio_id, symbol, name: null, market: null, currency: "EUR", side: "long", qty: "1", avg_price: "1", opened_at: null,
  mark: null, pnl_eur: null, pnl_pct: null, protection: "none", extended_beyond_stop: false,
});

const goal = (over: Partial<GoalProgress>): GoalProgress => ({
  goal_id: "g", name: "dicembre", horizon: "month", scope: "portfolio", portfolio_id: "us", portfolio_name: "USA", kind: "min",
  period_start: "2026-12-01", period_end: "2026-12-31", start_eur: "100", current_eur: "600", target_eur: null, change_eur: "12.40",
  pct: "2.1", target_pct: "3", gap_eur: null, elapsed_pct: "40", status: "in linea", as_of: null, ...over,
} as GoalProgress);

let role = "admin";
const server = setupServer(
  ...commonHandlers,
  http.get("*/api/auth/me", () => HttpResponse.json({ email: "a@example.com", totp_enabled: false, role })),
  http.get("*/api/kill-switch", () => HttpResponse.json({ on: false })),
  http.get("*/api/dashboard", () => HttpResponse.json(real)),
  ...planciaHandlers,
);
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => {
  server.resetHandlers();
  role = "admin";
});
afterAll(() => server.close());

describe("Plancia", () => {
  it("the PC strip: CPU and GPU temperature, the fans, the local model", async () => {
    renderApp("/");
    expect(await screen.findByRole("heading", { level: 1, name: "Plancia" })).toBeInTheDocument();
    const strip = await screen.findByRole("list", { name: "Stato del PC" });
    expect(await within(strip).findByText("61 °C")).toBeInTheDocument();
    expect(within(strip).getByText("48 °C")).toBeInTheDocument();
    expect(within(strip).getByText("2 di 2 girano")).toBeInTheDocument();
    expect(await within(strip).findByText("raggiungibile, caricato")).toBeInTheDocument();
  });

  it("«Conti reali»: the total, each account with its titles, the mood alert and its goal net of deposits", async () => {
    server.use(
      http.get("*/api/positions/open", () => HttpResponse.json({ positions: [position("eu", "XDWH.DE"), position("us", "PGR"), position("us", "MSI")] })),
      http.get("*/api/goals/progress", () => HttpResponse.json([goal({}), goal({ goal_id: "t", scope: "total", portfolio_id: null, name: "totale", change_eur: "20.00" })])),
    );
    renderApp("/");
    const card = (await screen.findByRole("list", { name: "Conti reali" })).closest("div.rounded-lg") as HTMLElement;
    expect(within(card).getByText("1.283,14 €")).toBeInTheDocument();
    expect(await within(card).findByTestId("real-net-result")).toHaveTextContent("Risultato al netto dei versamenti (totale): +20,00 €");
    const usa = within(card).getByRole("link", { name: "Portafoglio Reale USA" }).closest("li") as HTMLElement;
    expect(await within(usa).findByText("PGR · avviso")).toBeInTheDocument();
    expect(within(usa).getByText("MSI")).toBeInTheDocument();
    expect(within(usa).getByText(/Obiettivo «dicembre» \+3%, al netto dei versamenti: \+12,40 €/)).toBeInTheDocument();
    expect(within(usa).getByRole("progressbar", { name: "Obiettivo dicembre" })).toBeInTheDocument();
    expect(within(card).getByRole("link", { name: "Apri i portafogli" })).toHaveAttribute("href", "/portafogli");
  });

  it("the systems' tiles read their pages' data and link to them", async () => {
    renderApp("/");
    const umore = await screen.findByRole("region", { name: "Umore dei social" });
    expect(within(umore).getByText("Bluesky")).toBeInTheDocument();
    expect(await within(umore).findByText("415")).toBeInTheDocument();
    expect(within(umore).getByText("Avviso: PGR, in posizione")).toBeInTheDocument();
    expect(within(umore).getByText(/15 menzioni oggi, contro una media di 1,20/)).toBeInTheDocument();
    expect(within(umore).getByText(/storico in costruzione/)).toBeInTheDocument();
    expect(within(umore).queryByText(/reddit/i)).toBeNull();

    const gpu = screen.getByRole("region", { name: "Elaborazioni GPU" });
    expect(await within(gpu).findByText("807")).toBeInTheDocument();
    expect(within(gpu).getByText("2,9 s")).toBeInTheDocument();
    expect(within(gpu).getByText("239 schede oggi")).toBeInTheDocument();
    expect(await within(gpu).findByText("Umore dei social")).toBeInTheDocument();
    expect(within(gpu).getByRole("link", { name: "Apri Elaborazioni GPU" })).toHaveAttribute("href", "/elaborazioni-gpu");

    const sentinella = screen.getByRole("region", { name: "Sentinella" });
    expect(await within(sentinella).findByText("avvisi oggi sui 3 titoli in posizione")).toBeInTheDocument();
    expect(within(sentinella).getByText(/Wells Fargo declassa Uber/)).toBeInTheDocument();
    expect(within(sentinella).getByRole("link", { name: "Tutte le 37 notizie gravi di oggi" })).toBeInTheDocument();

    const ricerca = screen.getByRole("region", { name: "Ricerca notturna" });
    expect(await within(ricerca).findByText("1240")).toBeInTheDocument();
    expect(within(ricerca).getByRole("link", { name: "Apri Ricerca notturna" })).toHaveAttribute("href", "/ricerca-notturna");

    const lab = screen.getByRole("region", { name: "Laboratorio" });
    expect(await within(lab).findByText("1 strategia in prova")).toBeInTheDocument();
    expect(within(lab).getByRole("link", { name: "Prova L7" })).toHaveAttribute("href", "/portafogli/lp7");
    // revisione 15/12 (I1): the trial portfolios' euros are not real money
    expect(within(lab).getByText("SIMULATO")).toBeInTheDocument();
    expect(within(lab).getByText(/simulati, nessun denaro reale/)).toBeInTheDocument();

    const agenti = screen.getByRole("region", { name: "Agenti e Sestante" });
    expect(await within(agenti).findByText(/in attesa · sveglia programmata/)).toBeInTheDocument();
    expect(await within(agenti).findByText("ultima previsione riuscita il 12/12 09:00")).toBeInTheDocument();
    expect(within(agenti).getByRole("link", { name: "Apri Sestante" })).toHaveAttribute("href", "/sestante");
  });

  it("never an alert against an empty baseline", async () => {
    server.use(http.get("*/api/elaborazioni-gpu/umore", () =>
      HttpResponse.json({ ...UMORE, titoli: [{ ...UMORE.titoli[0], storico: false, avviso: true, segnali: ["picco_menzioni"] }] })));
    renderApp("/");
    const umore = await screen.findByRole("region", { name: "Umore dei social" });
    expect(await within(umore).findByText(/storico in costruzione/)).toBeInTheDocument();
    expect(within(umore).queryByText(/Avviso:/)).toBeNull();
    expect(within(umore).queryByText("picco di menzioni")).toBeNull();
  });

  it("a «Sola lettura» user sees no admin-only tile and makes none of their requests", async () => {
    role = "viewer";
    const asked: string[] = [];
    server.events.on("request:start", ({ request }) => asked.push(new URL(request.url).pathname));
    renderApp("/");
    expect(await screen.findByRole("region", { name: "Agenti" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Laboratorio" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Ricerca notturna" })).toBeInTheDocument();
    for (const name of ["Umore dei social", "Elaborazioni GPU", "Sentinella", "Agenti e Sestante"]) {
      expect(screen.queryByRole("region", { name })).toBeNull();
    }
    expect(asked.filter((p) => p === "/api/elaborazioni-gpu/umore" || p === "/api/flow/agents" || p === "/api/flow/health")).toEqual([]);
    server.events.removeAllListeners();
  });
});
