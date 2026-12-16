import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { toast } from "sonner";
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { renderApp } from "@/test/render";
import { commonHandlers } from "@/test/handlers";
import { haltFixture } from "@/test/halts";

vi.mock("@/lib/ws", async (orig) => ({
  ...(await orig<typeof import("@/lib/ws")>()),
  useLiveSocket: () => ({ socket: null, status: "open" }),
}));

let profilePosts: unknown[] = [];
let ratePuts: unknown[] = [];
const server = setupServer(
  ...commonHandlers,
  http.get("*/api/auth/me", () => HttpResponse.json({ email: "admin@example.com", totp_enabled: false })),
  http.get("*/api/kill-switch", () => HttpResponse.json({ on: false })),
  http.get("*/api/risk-profiles", () => HttpResponse.json([])),
  http.get("*/api/portfolios", () => HttpResponse.json([{ id: "p1", name: "Alfa" }])),
  http.get("*/api/interest-rates", () =>
    HttpResponse.json([{ kind: "loan", key: "*", annual_pct: "5" }]),
  ),
  http.get("*/api/settings/app", () =>
    HttpResponse.json({
      stale_quote_s: { us_equity: 120, eu_equity: 1200, crypto: 60, forex: 600 },
      default_spread_bps: { us_equity: 2, eu_equity: 5, crypto: 5, forex: 1 },
      timezone: "Europe/Rome",
    }),
  ),
  http.post("*/api/risk-profiles", async ({ request }) => {
    const body = await request.json();
    profilePosts.push(body);
    return HttpResponse.json({ id: "r1", ...(body as object) });
  }),
  http.put("*/api/interest-rates", async ({ request }) => {
    const body = await request.json();
    ratePuts.push(body);
    return HttpResponse.json(body);
  }),
);
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => {
  server.resetHandlers();
  profilePosts = [];
  ratePuts = [];
});
afterAll(() => server.close());

describe("Risk", () => {
  it("creates a profile with whitelist tags", async () => {
    const user = userEvent.setup();
    renderApp("/rischio");
    await user.click(await screen.findByRole("button", { name: "Nuovo profilo" }));
    const dialog = await screen.findByRole("dialog", { name: "Nuovo profilo di rischio" });
    await user.type(within(dialog).getByLabelText("Nome"), "Prudente");
    await user.type(within(dialog).getByLabelText("Simboli ammessi"), "AAPL{Enter}MSFT,");
    await user.type(within(dialog).getByLabelText("Perdita giornaliera massima (%)"), "2,5");
    await user.click(within(dialog).getByRole("button", { name: "Salva" }));
    await waitFor(() => expect(profilePosts).toHaveLength(1));
    expect(profilePosts[0]).toMatchObject({
      name: "Prudente",
      allowed_symbols: ["AAPL", "MSFT"],
      max_daily_loss_pct: "2.5",
      max_order_notional_eur: null,
      short_allowed: true,
    });
  });

  it("hides profile option fields while off", async () => {
    const user = userEvent.setup();
    renderApp("/rischio");
    await user.click(await screen.findByRole("button", { name: "Nuovo profilo" }));
    const dialog = await screen.findByRole("dialog", { name: "Nuovo profilo di rischio" });
    expect(within(dialog).queryByLabelText("Opzioni ammesse")).not.toBeInTheDocument();
    await user.type(within(dialog).getByLabelText("Nome"), "Senza");
    await user.click(within(dialog).getByRole("button", { name: "Salva" }));
    await waitFor(() => expect(profilePosts).toHaveLength(1));
    expect(Object.keys(profilePosts[0] as object).some((k) => k.startsWith("options_"))).toBe(false);
  });

  it("shows and saves profile option fields while on", async () => {
    server.use(
      http.get("*/api/settings/app", () =>
        HttpResponse.json({ stale_quote_s: {}, default_spread_bps: {}, timezone: "Europe/Rome", options: { on: true, live_on: false, short_covered_on: false } }),
      ),
    );
    const user = userEvent.setup();
    renderApp("/rischio");
    await user.click(await screen.findByRole("button", { name: "Nuovo profilo" }));
    const dialog = await screen.findByRole("dialog", { name: "Nuovo profilo di rischio" });
    await user.type(within(dialog).getByLabelText("Nome"), "Opzioni prova");
    await user.click(await within(dialog).findByLabelText("Opzioni ammesse"));
    const premium = within(dialog).getByLabelText("Premio massimo per ordine (EUR)");
    expect(premium).toHaveValue("200");
    await user.clear(premium);
    await user.type(premium, "300");
    expect(within(dialog).getByLabelText("Giorni minimi alla scadenza")).toHaveValue("7");
    await user.click(within(dialog).getByRole("button", { name: "Salva" }));
    await waitFor(() => expect(profilePosts).toHaveLength(1));
    expect(profilePosts[0]).toMatchObject({
      options_enabled: true,
      options_max_premium_trade_eur: "300",
      options_max_pct: "5",
      options_max_contracts_order: 5,
      options_min_dte: 7,
      options_max_dte: 120,
      options_max_spread_pct: "15",
      options_close_days_before: 1,
    });
  });

  it("edits the \"Quando usarlo\" description", async () => {
    const user = userEvent.setup();
    renderApp("/rischio");
    await user.click(await screen.findByRole("button", { name: "Nuovo profilo" }));
    const dialog = await screen.findByRole("dialog", { name: "Nuovo profilo di rischio" });
    await user.type(within(dialog).getByLabelText("Nome"), "Calmo");
    await user.type(within(dialog).getByLabelText("Quando usarlo"), "  Mercati calmi  ");
    await user.click(within(dialog).getByRole("button", { name: "Salva" }));
    await waitFor(() => expect(profilePosts).toHaveLength(1));
    expect(profilePosts[0]).toMatchObject({ name: "Calmo", description: "Mercati calmi" });
  });

  it("edits the safety-close margin of a profile", async () => {
    const user = userEvent.setup();
    server.use(
      http.get("*/api/risk-profiles", () =>
        HttpResponse.json([{ id: "r1", name: "Prudente", max_order_notional_eur: null, max_position_pct: null, max_daily_loss_pct: null, max_daily_loss_eur: null, allowed_symbols: [], allowed_asset_classes: [], allowed_markets: [], short_allowed: true, description: null, day_close_limit_margin_pct: "0.5" }]),
      ),
      http.patch("*/api/risk-profiles/r1", async ({ request }) => {
        const b = await request.json();
        profilePosts.push(b);
        return HttpResponse.json({ id: "r1", ...(b as object) });
      }),
    );
    renderApp("/rischio");
    await user.click(await screen.findByRole("button", { name: "Modifica Prudente" }));
    const dialog = await screen.findByRole("dialog");
    const field = within(dialog).getByLabelText("Margine del limite nella chiusura di sicurezza (%)");
    expect(field).toHaveValue("0,5");
    await user.clear(field);
    await user.type(field, "1,2");
    await user.click(within(dialog).getByRole("button", { name: "Salva" }));
    await waitFor(() => expect(profilePosts).toHaveLength(1));
    expect(profilePosts[0]).toMatchObject({ day_close_limit_margin_pct: "1.2" });
  });

  it("saves the whole interest-rate table and requires the loan fallback", async () => {
    const user = userEvent.setup();
    renderApp("/rischio");
    const rate = await screen.findByLabelText("Tasso annuo % 1");
    await user.clear(rate);
    await user.type(rate, "4,5");
    await user.click(screen.getByRole("button", { name: "Aggiungi tasso" }));
    await user.type(screen.getByLabelText("Chiave tasso 2"), "USD");
    await user.click(screen.getByRole("button", { name: "Salva tassi" }));
    await waitFor(() =>
      expect(ratePuts).toEqual([
        [
          { kind: "loan", key: "*", annual_pct: "4.5" },
          { kind: "loan", key: "USD", annual_pct: "0" },
        ],
      ]),
    );
    await user.click(screen.getByRole("button", { name: "Rimuovi tasso 1" }));
    await user.click(screen.getByRole("button", { name: "Salva tassi" }));
    expect(await screen.findByText(/tasso di ripiego/)).toBeInTheDocument();
    expect(ratePuts).toHaveLength(1);
  });

  it("saves API decimals unchanged after prefilling them as it-IT input", async () => {
    const user = userEvent.setup();
    server.use(http.get("*/api/interest-rates", () => HttpResponse.json([{ kind: "loan", key: "*", annual_pct: "1.125" }])));
    renderApp("/rischio");
    expect(await screen.findByLabelText("Tasso annuo % 1")).toHaveValue("1,125");
    await user.click(screen.getByRole("button", { name: "Salva tassi" }));
    await waitFor(() => expect(ratePuts).toEqual([[{ kind: "loan", key: "*", annual_pct: "1.125" }]]));
    expect(await screen.findByLabelText("Tasso annuo % 1")).toHaveValue("1,125");
  });

  it("shows each profile as a compact card: limit chips, clamped text, symbol count", async () => {
    const user = userEvent.setup();
    const long = "Strategia passiva su ETF ampi: ".repeat(8).trim();
    const symbols = Array.from({ length: 20 }, (_, i) => `ETF${i}`);
    server.use(
      http.get("*/api/risk-profiles", () =>
        HttpResponse.json([
          {
            id: "p5", name: "5 · Passivo ETF", max_order_notional_eur: "2500", max_position_pct: "30",
            max_daily_loss_pct: "3", max_daily_loss_eur: null, allowed_symbols: symbols,
            allowed_asset_classes: ["us_equity", "eu_equity"], allowed_markets: [], short_allowed: false,
            description: long, portfolios_count: 2,
          },
        ]),
      ),
    );
    renderApp("/rischio");
    const card = await screen.findByRole("listitem", { name: "Profilo 5 · Passivo ETF" });
    expect(within(card).getByText("Ordine max: 2.500 €")).toBeInTheDocument();
    expect(within(card).getByText("Posizione max: 30%")).toBeInTheDocument();
    expect(within(card).getByText("Perdita giorno: 3%")).toBeInTheDocument();
    expect(within(card).getByText("Scoperto: no")).toBeInTheDocument();
    expect(within(card).getByText("Classi: Azioni USA, Azioni EU")).toBeInTheDocument();
    expect(within(card).getByText("Mercati: tutti")).toBeInTheDocument();
    expect(within(card).getByText("2 portafogli attivi")).toBeInTheDocument();
    const text = within(card).getByText(long);
    expect(text).toHaveAttribute("title", long);
    expect(text.className).toContain("line-clamp-2");
    await user.click(within(card).getByRole("button", { name: "Mostra tutto" }));
    expect(text.className).not.toContain("line-clamp-2");

    expect(within(card).queryByRole("list", { name: /Simboli ammessi/ })).not.toBeInTheDocument();
    await user.click(within(card).getByRole("button", { name: "Simboli: 20" }));
    const list = within(card).getByRole("list", { name: "Simboli ammessi da 5 · Passivo ETF" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(20);
  });

  it("has no real-order fuse field (removed 03/12/2026)", async () => {
    const user = userEvent.setup();
    renderApp("/rischio");
    await user.click(await screen.findByRole("button", { name: "Nuovo profilo" }));
    const dialog = await screen.findByRole("dialog", { name: "Nuovo profilo di rischio" });
    expect(within(dialog).queryByLabelText(/fusibile/)).not.toBeInTheDocument();
    await user.type(within(dialog).getByLabelText("Nome"), "Reale");
    await user.click(within(dialog).getByRole("button", { name: "Salva" }));
    await waitFor(() => expect(profilePosts).toHaveLength(1));
    expect(profilePosts[0]).not.toHaveProperty("max_live_orders_per_hour");
  });

  it("adds every symbol of a pasted list", async () => {
    const user = userEvent.setup();
    renderApp("/rischio");
    await user.click(await screen.findByRole("button", { name: "Nuovo profilo" }));
    const dialog = await screen.findByRole("dialog", { name: "Nuovo profilo di rischio" });
    await user.type(within(dialog).getByLabelText("Nome"), "Lista");
    await user.click(within(dialog).getByLabelText("Simboli ammessi"));
    await user.paste("AAPL, MSFT NVDA");
    await user.click(within(dialog).getByRole("button", { name: "Salva" }));
    await waitFor(() => expect(profilePosts).toHaveLength(1));
    expect(profilePosts[0]).toMatchObject({ allowed_symbols: ["AAPL", "MSFT", "NVDA"] });
  });
});

describe("Risk «Blocco aperture»", () => {
  it("sets a halt on one portfolio and shows active halts and history", async () => {
    const user = userEvent.setup();
    const success = vi.spyOn(toast, "success");
    const posts: unknown[] = [];
    server.use(
      http.get("*/api/halts", () =>
        HttpResponse.json({
          active: [haltFixture()],
          history: [
            haltFixture({
              id: 7, active: false, reason: "Vecchio blocco", set_by: "admin:admin@example.com", set_by_name: "admin@example.com",
              cleared_by: "agent:a9", cleared_by_name: "CEO SMTrading", cleared_at: "2026-11-13T12:00:00Z",
            }),
          ],
        }),
      ),
      http.post("*/api/halts", async ({ request }) => {
        posts.push(await request.json());
        return HttpResponse.json({ halt: haltFixture({ id: 8 }), changed: true, canceled: 2 });
      }),
    );
    server.use(
      http.get("*/api/portfolios", () =>
        HttpResponse.json([
          { id: "p1", name: "Alfa", status: "active" },
          { id: "p9", name: "Vecchio", status: "archived" },
        ]),
      ),
    );
    renderApp("/rischio");
    const active = await screen.findByRole("list", { name: "Blocchi attivi" });
    expect(active).toHaveTextContent("Tutti i portafogli — Drawdown oltre il 5%");
    expect(within(active).getByRole("button", { name: "Revoca" })).toBeInTheDocument();
    const history = screen.getByRole("table", { name: "Storico blocchi" });
    expect(history).toHaveTextContent("Vecchio blocco");
    expect(history).toHaveTextContent("CEO SMTrading");

    await user.click(screen.getByRole("button", { name: "Sospendi aperture" }));
    expect(await screen.findByText("Il motivo è obbligatorio")).toBeInTheDocument();
    expect(posts).toEqual([]);

    const scope = screen.getByLabelText("Ambito");
    await waitFor(() => expect(within(scope).getByRole("option", { name: "Alfa" })).toBeInTheDocument());
    expect(within(scope).queryByRole("option", { name: "Vecchio" })).not.toBeInTheDocument();
    expect(screen.getByLabelText("Motivo")).toHaveAttribute("maxlength", "500");
    await user.selectOptions(scope, "p1");
    await user.type(screen.getByLabelText("Motivo"), "  Earnings  ");
    await user.click(screen.getByRole("button", { name: "Sospendi aperture" }));
    await waitFor(() => expect(posts).toEqual([{ scope: "portfolio", portfolio_id: "p1", reason: "Earnings" }]));
    await waitFor(() => expect(success).toHaveBeenCalledWith("Blocco aperture attivato (2 ordini annullati)"));
  });
});

describe("Risk · revisione 15/12 (2·G1): a profile of a real account changes only after a summary", () => {
  const r1 = {
    id: "r1", name: "U · Reale USA", max_order_notional_eur: "500", max_position_pct: "20", max_daily_loss_pct: "3",
    max_daily_loss_eur: null, allowed_symbols: [], allowed_asset_classes: [], allowed_markets: [], short_allowed: false,
    description: "conto vero", day_close_limit_margin_pct: "0.5", portfolios_count: 1,
  };
  let patches: unknown[] = [];
  function useProfile(portfolios: object[]) {
    patches = [];
    server.use(
      http.get("*/api/risk-profiles", () => HttpResponse.json([r1])),
      http.get("*/api/portfolios", () => HttpResponse.json(portfolios)),
      http.patch("*/api/risk-profiles/r1", async ({ request }) => {
        const b = await request.json();
        patches.push(b);
        return HttpResponse.json({ ...r1, ...(b as object) });
      }),
    );
  }

  it("shows before → after, the real portfolios and a removed limit in red, then saves", async () => {
    useProfile([{ id: "rea", name: "Portafoglio Reale USA", risk_profile_id: "r1", mode: "reale", live_state: "armed" }]);
    const user = userEvent.setup();
    renderApp("/rischio");
    await user.click(await screen.findByRole("button", { name: "Modifica U · Reale USA" }));
    const dialog = await screen.findByRole("dialog");
    const notional = within(dialog).getByLabelText("Controvalore massimo per ordine (EUR)");
    await user.clear(notional);
    await user.type(notional, "600");
    await user.clear(within(dialog).getByLabelText("Perdita giornaliera massima (%)"));
    await user.click(within(dialog).getByRole("button", { name: "Salva" }));

    const review = await screen.findByRole("region", { name: "Riepilogo delle modifiche" });
    expect(patches).toEqual([]);
    expect(review).toHaveTextContent("Portafoglio Reale USA");
    const rows = within(review).getAllByRole("listitem");
    expect(rows.map((r) => r.textContent)).toEqual([
      expect.stringMatching(/Controvalore massimo per ordine \(EUR\).*500.*→.*600/),
      expect.stringMatching(/Perdita giornaliera massima \(%\).*3.*→.*nessun limite.*LIMITE TOLTO/),
    ]);
    expect(within(review).getByText(/LIMITE TOLTO/)).toHaveClass("text-loss");

    await user.click(within(dialog).getByRole("button", { name: "Indietro" }));
    expect(within(dialog).getByLabelText("Controvalore massimo per ordine (EUR)")).toHaveValue("600");
    await user.click(within(dialog).getByRole("button", { name: "Salva" }));
    await user.click(await within(dialog).findByRole("button", { name: "Conferma e salva" }));
    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0]).toMatchObject({ max_order_notional_eur: "600", max_daily_loss_pct: null, max_position_pct: "20" });
  });

  it("asks also on a simulated profile when a limit is removed", async () => {
    useProfile([]);
    const user = userEvent.setup();
    renderApp("/rischio");
    await user.click(await screen.findByRole("button", { name: "Modifica U · Reale USA" }));
    const dialog = await screen.findByRole("dialog");
    await user.clear(within(dialog).getByLabelText("Posizione massima (% equity)"));
    await user.click(within(dialog).getByRole("button", { name: "Salva" }));
    const review = await screen.findByRole("region", { name: "Riepilogo delle modifiche" });
    expect(review).toHaveTextContent(/LIMITE TOLTO/);
    expect(review).not.toHaveTextContent(/denaro reale/);
    expect(patches).toEqual([]);
  });

  it("saves at once a profile of no real account without a removed limit", async () => {
    useProfile([]);
    const user = userEvent.setup();
    renderApp("/rischio");
    await user.click(await screen.findByRole("button", { name: "Modifica U · Reale USA" }));
    const dialog = await screen.findByRole("dialog");
    const notional = within(dialog).getByLabelText("Controvalore massimo per ordine (EUR)");
    await user.clear(notional);
    await user.type(notional, "450");
    await user.click(within(dialog).getByRole("button", { name: "Salva" }));
    await waitFor(() => expect(patches).toHaveLength(1));
    expect(screen.queryByRole("region", { name: "Riepilogo delle modifiche" })).not.toBeInTheDocument();
  });
});
