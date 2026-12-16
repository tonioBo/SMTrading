import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import type { Campaign, CampaignCloseCheck } from "@/api/types";
import { renderApp } from "@/test/render";
import { commonHandlers } from "@/test/handlers";

vi.mock("@/lib/ws", async (orig) => ({
  ...(await orig<typeof import("@/lib/ws")>()),
  useLiveSocket: () => ({ socket: null, status: "open" }),
}));

const campaign: Campaign = {
  id: "c1", name: "Prova novembre", start_date: "2026-11-02", end_date: "2026-11-30", notes: "prima prova",
  status: "attiva", created_by: "a@example.com", created_at: "2026-11-02T08:00:00Z", closed_at: null, closed_by: null,
  portfolios: [
    { id: "p1", name: "Alfa", status: "active", base_currency: "EUR", created: true, broker_link_name: "Alpaca prova", broker_kind: "alpaca_paper" },
  ],
  goals: [
    {
      id: "g1", name: "campagna", horizon: "custom", start_date: "2026-11-02", end_date: "2026-11-30", recurring: false,
      scope: "portfolio", portfolio_id: "p1", target_pct: "3", kind: "min", benchmark: null, active: true,
      closes_positions: true, created_at: "2026-11-02T08:00:00Z", updated_at: "2026-11-02T08:00:00Z",
      portfolio_name: "Alfa", portfolio_archived: false,
    },
  ],
};

const check: CampaignCloseCheck = {
  campaign_id: "c1", status: "attiva", open_positions: 1, open_orders: 0,
  portfolios: [
    {
      id: "p1", name: "Alfa", status: "active", archived: false, broker_link_name: "Alpaca prova",
      positions: [{ symbol: "AAPL", qty: "2" }], open_orders: [], can_archive: false, archive_blocker: "Scollega prima il broker",
    },
    {
      id: "p2", name: "Beta", status: "active", archived: false, broker_link_name: null, positions: [], open_orders: [],
      can_archive: true, archive_blocker: null,
    },
  ],
  plans: [],
};

let role: "admin" | "viewer" = "admin";
let calls: { path: string; body: unknown }[] = [];

const server = setupServer(
  ...commonHandlers,
  http.get("*/api/auth/me", () => HttpResponse.json({ email: "a@example.com", role, totp_enabled: false })),
  http.get("*/api/kill-switch", () => HttpResponse.json({ on: false })),
  http.get("*/api/campaigns", () => HttpResponse.json([campaign])),
  http.get("*/api/portfolios", () =>
    HttpResponse.json([
      { id: "p2", name: "Beta", status: "active", mode: "simulazione", mode_label: "SMTrading (simulato)", broker_link_id: null },
      { id: "p9", name: "Reale", status: "active", mode: "reale", mode_label: "Alpaca (reale)", broker_link_id: "l9" },
      { id: "p8", name: "Opzioni prova", status: "active", mode: "simulazione", mode_label: "SMTrading (simulato)", broker_link_id: null, hidden: true },
    ]),
  ),
  http.get("*/api/risk-profiles", () => HttpResponse.json([{ id: "r1", name: "Prudente" }])),
  http.get("*/api/broker-links", () =>
    HttpResponse.json([
      { id: "l1", name: "Alpaca prova", kind: "alpaca_paper", enabled: true, live_state: null, status: "ok", portfolios: [] },
      { id: "l9", name: "Conto vero", kind: "alpaca_live", enabled: true, live_state: "armed", status: "ok", portfolios: [] },
    ]),
  ),
  http.get("*/api/campaigns/:id/close-check", () => HttpResponse.json(check)),
  http.post("*/api/campaigns/:id/close", async ({ request }) => {
    calls.push({ path: "close", body: await request.json() });
    return HttpResponse.json({ ...campaign, status: "conclusa", closed_at: "2026-11-30T18:00:00Z" });
  }),
);
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => {
  server.resetHandlers();
  role = "admin";
  calls = [];
});
afterAll(() => server.close());

describe("Campagne", () => {
  it("lists the campaigns with their portfolios, goals and report", async () => {
    renderApp("/campagne");
    expect(await screen.findByText("Prova novembre")).toBeInTheDocument();
    expect(screen.getByText("02/11/2026 – 30/11/2026")).toBeInTheDocument();
    expect(screen.getByText("Attiva")).toBeInTheDocument();
    expect(screen.getByText(/conto di prova Alpaca prova/)).toBeInTheDocument();
    expect(screen.getByText("campagna · Alfa · 3,00% · piano")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Scarica resoconto/ })).toHaveAttribute("href", "/api/campaigns/c1/report.pdf");
  });

  it("is a history only: no «Nuova campagna», no «Agenti contro regole» (15/12, only the real accounts)", async () => {
    renderApp("/campagne");
    expect(await screen.findByText("Prova novembre")).toBeInTheDocument();
    expect(screen.getByText(/non si creano più campagne/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Nuova campagna" })).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Agenti contro regole" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Chiudi campagna/ })).toBeInTheDocument(); // closing stays
  });

  it("closes a campaign: blockers shown, archive choices sent, final report offered", async () => {
    const user = userEvent.setup();
    renderApp("/campagne");
    await user.click(await screen.findByRole("button", { name: /Chiudi campagna/ }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("Non archiviabile: Scollega prima il broker")).toBeInTheDocument();
    expect(within(dialog).getByRole("checkbox", { name: /Archivia Alfa/ })).toBeDisabled();
    expect(within(dialog).getByText("Posizioni: AAPL 2")).toBeInTheDocument();
    await user.click(within(dialog).getByRole("checkbox", { name: /Archivia Beta/ }));
    await user.click(within(dialog).getByRole("button", { name: "Concludi la campagna" }));
    expect(await within(dialog).findByText("Campagna conclusa.")).toBeInTheDocument();
    expect(calls.find((c) => c.path === "close")!.body).toEqual({ archive_portfolio_ids: ["p2"], notes: "prima prova" });
    expect(within(dialog).getByRole("link", { name: /resoconto finale/ })).toHaveAttribute("href", "/api/campaigns/c1/report.pdf");
  });

  it("offers the period report and hides the admin buttons from a viewer", async () => {
    role = "viewer";
    const user = userEvent.setup();
    renderApp("/campagne");
    expect(await screen.findByText("Prova novembre")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Nuova campagna" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Chiudi campagna/ })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Resoconto" }));
    const dialog = await screen.findByRole("dialog");
    const from = within(dialog).getByLabelText("Dal");
    await user.clear(from);
    await user.type(from, "2026-11-01");
    const to = within(dialog).getByLabelText("Al");
    await user.clear(to);
    await user.type(to, "2026-11-19");
    await user.click(within(dialog).getByRole("checkbox", { name: "Beta" }));
    expect(within(dialog).getByRole("link", { name: /Scarica PDF/ })).toHaveAttribute(
      "href",
      "/api/reports/period.pdf?from=2026-11-01&to=2026-11-19&portfolio_ids=p2",
    );
  });
});

describe("Campagne · revisione 15/12 (2·I6)", () => {
  it("a real-money link is «conto reale», in red, never «conto di prova»", async () => {
    server.use(
      http.get("*/api/campaigns", () =>
        HttpResponse.json([
          { ...campaign, portfolios: [{ ...campaign.portfolios[0], broker_link_name: "Alpaca vero", broker_kind: "alpaca_live" }] },
        ]),
      ),
    );
    renderApp("/campagne");
    const label = await screen.findByText(/conto reale Alpaca vero/);
    expect(label).toHaveClass("text-loss");
    expect(screen.queryByText(/conto di prova/)).not.toBeInTheDocument();
  });
});

