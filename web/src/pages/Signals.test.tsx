import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import type { IntradayTrigger, SignalsResponse } from "@/api/types";
import { SIGNALS_REFRESH_MS } from "@/api/hooks/signals";
import { renderApp } from "@/test/render";
import { commonHandlers } from "@/test/handlers";

vi.mock("@/lib/ws", async (orig) => ({
  ...(await orig<typeof import("@/lib/ws")>()),
  useLiveSocket: () => ({ socket: null, status: "open" }),
}));

const signals: SignalsResponse = {
  as_of: "2026-11-16T15:00:00Z",
  portfolios: [
    {
      portfolio_id: "p1",
      portfolio_name: "Crescita",
      strategies: [
        {
          ref: "STR-001",
          name: "RSI reversion",
          type: "rsi_reversion",
          params: { period: 14, entry: 30 },
          timeframe: "1d",
          status: "ok",
          symbols: [
            { symbol: "AAPL", last: "190.5", indicator: "RSI(14)", value_closed: "31.2", value_now: "29.8", threshold: "30", direction: "below", distance: "-0.2", triggered_closed: false, triggered_now: true, as_of: "2026-11-16T14:59:00Z" },
            { symbol: "MSFT", last: "410", indicator: "RSI(14)", value_closed: "34.5", value_now: null, threshold: "30", direction: "below", distance: "4.5", triggered_closed: false, triggered_now: false, as_of: "2026-11-16T14:58:00Z" },
            { symbol: "NVDA", last: "120", indicator: "RSI(14)", value_closed: "28", value_now: "33", threshold: "30", direction: "below", distance: "3", triggered_closed: true, triggered_now: false, as_of: "2026-11-16T14:58:00Z" },
            { symbol: "TSLA", last: "250", indicator: "RSI(14)", value_closed: "60", value_now: "61", threshold: "30", direction: "below", distance: "31", triggered_closed: false, triggered_now: false, as_of: "2026-11-16T14:58:00Z" },
          ],
        },
        { ref: "STR-002", name: "Pairs", type: "pairs", params: {}, timeframe: "1h", status: "non supportata", symbols: [] },
      ],
    },
  ],
};

let current: SignalsResponse = signals;
let triggers: IntradayTrigger[] = [];
let fetches = 0;
const server = setupServer(
  http.get("*/api/auth/me", () => HttpResponse.json({ email: "v@example.com", role: "viewer", totp_enabled: false })),
  http.get("*/api/kill-switch", () => HttpResponse.json({ on: false })),
  http.get("*/api/intraday/triggers", () => HttpResponse.json(triggers)),
  http.get("*/api/signals", () => {
    fetches += 1;
    return HttpResponse.json(current);
  }),
  ...commonHandlers, // last: the handlers above (this page's data) take precedence
);
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => {
  server.resetHandlers();
  current = signals;
  triggers = [];
  fetches = 0;
  vi.useRealTimers();
});
afterAll(() => server.close());


/** Opens a strategy's row and returns its per-symbol list. */
async function expand(user: ReturnType<typeof userEvent.setup>, ref: string) {
  await user.click(await screen.findByRole("button", { name: new RegExp(ref) }));
  return screen.getByRole("list", { name: `Segnali ${ref}` });
}

const item = (list: HTMLElement, symbol: string) => within(list).getByText(symbol).closest("li") as HTMLElement;

describe("Signals", () => {
  it("groups by portfolio with counts, one compact row per strategy, details on demand", async () => {
    const user = userEvent.setup();
    current = { ...signals, portfolios: [{ ...signals.portfolios[0], portfolio_code: "CRE" }] };
    renderApp("/segnali");
    expect(await screen.findByRole("heading", { name: "Segnali" })).toBeInTheDocument();
    expect(await screen.findByText("Crescita · CRE")).toBeInTheDocument();
    expect(screen.getByText("2 strategie · 4 simboli · 2 segnali adesso")).toBeInTheDocument();
    const row = screen.getByRole("button", { name: /STR-001/ });
    expect(row).toHaveAttribute("aria-expanded", "false");
    expect(within(row).getByText("rimbalzo")).toHaveAttribute("title", "rsi_reversion");
    expect(within(row).getByText("2 pronti a entrare · 0 in posizione · 2 in attesa")).toBeInTheDocument();
    expect(screen.getByText("non supportata")).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Segnali STR-001" })).not.toBeInTheDocument();
    const list = await expand(user, "STR-001");
    expect(screen.getByText("parametri: period=14, entry=30")).toBeInTheDocument();
    expect(within(item(list, "AAPL")).getByText("🟢 scatterebbe ora")).toBeInTheDocument();
    expect(within(item(list, "AAPL")).getByText("RSI(14) 29,8 — sotto 30,0: segnale d'ingresso")).toBeInTheDocument();
    expect(within(item(list, "MSFT")).getByText("🟡 vicino")).toBeInTheDocument();
    expect(within(item(list, "MSFT")).getByText("RSI(14) 34,5 — sopra 30,0: nessun segnale (manca 4,5)")).toBeInTheDocument();
    expect(within(item(list, "NVDA")).getByText("🟢 segnale sulla chiusura")).toBeInTheDocument();
    expect(within(item(list, "TSLA")).getByText("⚪ lontano")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Crescita/ }));
    expect(screen.queryByRole("button", { name: /STR-001/ })).not.toBeInTheDocument();
  });

  it("lists the active signals first: entries ready to go", async () => {
    renderApp("/segnali");
    const active = await screen.findByRole("list", { name: "Segnali attivi adesso" });
    expect(screen.getByText("Segnali attivi adesso (2)")).toBeInTheDocument();
    const rows = within(active).getAllByRole("listitem");
    expect(rows.map((r) => within(r).getByText(/^[A-Z]{3,4}$/).textContent)).toEqual(["AAPL", "NVDA"]);
    expect(within(rows[0]).getByText("ingresso")).toBeInTheDocument();
    expect(within(rows[0]).getByText("Crescita · STR-001 · rimbalzo · 1d")).toBeInTheDocument();
  });

  it("shows «in posizione» / «ordine in attesa» instead of the signal, not as active", async () => {
    const user = userEvent.setup();
    const base = signals.portfolios[0].strategies[0];
    current = {
      ...signals,
      portfolios: [{
        ...signals.portfolios[0],
        strategies: [{
          ...base,
          symbols: [
            { ...base.symbols[0], position: { qty: "0.51", avg_price: "258" }, open_entry: false },
            { ...base.symbols[2], position: null, open_entry: true },
          ],
        }],
      }],
    };
    renderApp("/segnali");
    expect(await screen.findByText("Nessun segnale attivo adesso")).toBeInTheDocument();
    expect(screen.getByText("0 pronti a entrare · 1 in posizione · 1 in attesa")).toBeInTheDocument();
    const list = await expand(user, "STR-001");
    expect(within(item(list, "AAPL")).getByText("📌 in posizione")).toBeInTheDocument();
    expect(within(item(list, "AAPL")).queryByText("🟢 scatterebbe ora")).not.toBeInTheDocument();
    expect(within(item(list, "NVDA")).getByText("⏳ ordine in attesa")).toBeInTheDocument();
  });

  it("in position: the exit rule in words with its badge; a firing exit is active", async () => {
    const user = userEvent.setup();
    const base = signals.portfolios[0].strategies[0];
    const held = { position: { qty: "1", avg_price: "100" }, open_entry: false };
    current = {
      ...signals,
      portfolios: [{
        ...signals.portfolios[0],
        strategies: [{
          ...base,
          symbols: [
            { ...base.symbols[0], ...held, exit: { rule: "RSI 14 sopra 70", value: "8.04", threshold: "70", distance: "61.96", triggered: false } },
            { ...base.symbols[1], ...held, exit: { rule: "RSI 14 sopra 70", value: "75.5", threshold: "70", distance: "-5.5", triggered: true } },
            { ...base.symbols[2], ...held, exit: { rule: "RSI 14 sopra 70", value: "60", threshold: "70", distance: "10", triggered: false } },
            { ...base.symbols[3], position: null, exit: null },
          ],
        }],
      }],
    };
    renderApp("/segnali");
    const active = await screen.findByRole("list", { name: "Segnali attivi adesso" });
    expect(within(active).getByText("uscita")).toBeInTheDocument();
    expect(within(active).getByText("MSFT")).toBeInTheDocument();
    expect(within(active).getByText("uscita: RSI 14 sopra 70 · attuale 75,5 — segnale d'uscita")).toBeInTheDocument();
    const list = await expand(user, "STR-001");
    expect(within(item(list, "AAPL")).getByText("uscita: RSI 14 sopra 70 · attuale 8,0 — non ancora")).toBeInTheDocument();
    expect(within(item(list, "AAPL")).queryByText(/uscita (scatterebbe|vicina)/)).not.toBeInTheDocument();
    expect(within(item(list, "MSFT")).getByText("🔻 uscita scatterebbe")).toBeInTheDocument();
    expect(within(item(list, "NVDA")).getByText("🟡 uscita vicina")).toBeInTheDocument();
    expect(within(item(list, "TSLA")).queryByText(/uscita/)).not.toBeInTheDocument();
  });

  it("cross_up already above: «già sopra · attende un nuovo incrocio», not «vicino»", async () => {
    const user = userEvent.setup();
    current = {
      ...signals,
      portfolios: [{
        ...signals.portfolios[0],
        strategies: [{
          ref: "STR-106", name: "Incrocio", type: "sma_cross", params: { fast: 1, slow: 50 }, timeframe: "1d", status: "ok",
          symbols: [
            { symbol: "DIA", last: "440", indicator: "Chiusura / SMA 50", value_closed: "440", value_now: "441", threshold: "435", direction: "cross_up", distance: "-6", triggered_closed: false, triggered_now: false, as_of: "2026-11-16T14:58:00Z" },
          ],
        }],
      }],
    };
    renderApp("/segnali");
    expect(await screen.findByText("incrocio di medie")).toBeInTheDocument();
    const list = await expand(user, "STR-106");
    expect(within(list).getByText("⚪ già sopra · attende un nuovo incrocio")).toBeInTheDocument();
    expect(within(list).getByText("Chiusura 441,00 — sopra SMA 50 (435,00): attende un nuovo incrocio")).toBeInTheDocument();
    expect(within(list).queryByText("🟡 vicino")).not.toBeInTheDocument();
  });

  it("labels momentum and donchian, shows the entry filters and the ATR stop exit", async () => {
    const user = userEvent.setup();
    current = {
      ...signals,
      portfolios: [{
        ...signals.portfolios[0],
        strategies: [
          {
            ref: "STR-201", name: "Momentum settori", type: "momentum", params: { lookback: 63, skip: 5, enter_above: "2", exit_below: "0", max_atr_pct: "3", atr_period: 14 }, timeframe: "1d", status: "ok",
            symbols: [
              { symbol: "XLE", last: "90", indicator: "ROC 63 (salta 5)", value_closed: "4.5", value_now: null, threshold: "2", direction: "above", distance: "-2.5", triggered_closed: false, triggered_now: false, as_of: "2026-11-16T14:58:00Z",
                filters: [{ rule: "ATR 14 al massimo 3% del prezzo", value: "4.2", threshold: "3", passed: false }] },
              { symbol: "XLF", last: "45", indicator: "ROC 63 (salta 5)", value_closed: "1.2", value_now: null, threshold: "2", direction: "above", distance: "0.8", triggered_closed: false, triggered_now: false, as_of: "2026-11-16T14:58:00Z",
                position: { qty: "2", avg_price: "44" }, exit: { rule: "ROC 63 (salta 5) sotto 0", value: "1.2", threshold: "0", distance: "1.2", triggered: false } },
            ],
          },
          {
            ref: "STR-202", name: "Donchian", type: "donchian", params: { entry: 20, exit: 10, atr_stop: "2", atr_period: 14 }, timeframe: "1d", status: "ok",
            symbols: [
              { symbol: "XLV", last: "140", indicator: "Chiusura / massimo 20", value_closed: "140", value_now: null, threshold: "145", direction: "above", distance: "5", triggered_closed: false, triggered_now: false, as_of: "2026-11-16T14:58:00Z",
                position: { qty: "1", avg_price: "130" }, exit: { rule: "Chiusura sotto stop 2 × ATR 14", value: "140", threshold: "138", distance: "2", triggered: false } },
            ],
          },
          {
            ref: "STR-203", name: "RSI con trend", type: "rsi_reversion", params: { period: 2, buy_below: "10", sell_above: "70", sma_filter: 200 }, timeframe: "1d", status: "ok",
            symbols: [
              { symbol: "XLU", last: "70", indicator: "RSI 2", value_closed: "5", value_now: null, threshold: "10", direction: "below", distance: "-5", triggered_closed: true, triggered_now: true, as_of: "2026-11-16T14:58:00Z",
                filters: [{ rule: "Chiusura sopra SMA 200", value: "70", threshold: "66.5", passed: true }] },
            ],
          },
        ],
      }],
    };
    renderApp("/segnali");
    expect(await screen.findByText("forza relativa")).toHaveAttribute("title", "momentum");
    expect(screen.getByText("canali")).toBeInTheDocument();
    const mom = await expand(user, "STR-201");
    expect(within(item(mom, "XLE")).getByText("⛔ soglia raggiunta · bloccato dal filtro")).toBeInTheDocument();
    expect(within(item(mom, "XLE")).getByText("ROC 63 (salta 5) 4,5 — sopra 2,0: soglia raggiunta, bloccato dal filtro")).toBeInTheDocument();
    expect(within(item(mom, "XLE")).getByText("filtro: ATR 14 al massimo 3% del prezzo · attuale 4,20% · blocca l'ingresso")).toBeInTheDocument();
    expect(within(item(mom, "XLF")).getByText("uscita: ROC 63 (salta 5) sotto 0 · attuale 1,2 — non ancora")).toBeInTheDocument();
    expect(within(item(mom, "XLF")).getByText("🟡 uscita vicina")).toBeInTheDocument(); // 1.2 <= 2 ROC points
    const don = await expand(user, "STR-202");
    expect(within(don).getByText("uscita: Chiusura sotto stop 2 × ATR 14 (138,00) · attuale 140,00 — non ancora")).toBeInTheDocument();
    expect(within(don).getByText("Chiusura / massimo 20 140,00 — sotto 145,00: nessun segnale (manca 5,00)")).toBeInTheDocument();
    const rsi = await expand(user, "STR-203");
    expect(within(rsi).getByText("filtro: Chiusura sopra SMA 200 (66,50) · attuale 70,00 · ok")).toBeInTheDocument();
    expect(within(rsi).getByText("🟢 scatterebbe ora")).toBeInTheDocument();
  });

  it("says «dati non disponibili» for a symbol whose data could not be read", async () => {
    const user = userEvent.setup();
    current = {
      as_of: "2026-11-16T15:00:00Z",
      portfolios: [{
        portfolio_id: "p1", portfolio_name: "Crescita",
        strategies: [{
          ref: "STR-009", name: "RSI rotto", type: "rsi_reversion", params: { period: 14, entry: 30 }, timeframe: "1d", status: "dati incompleti",
          symbols: [
            { symbol: "ZZZ", last: null, indicator: null, value_closed: null, value_now: null, threshold: null, direction: null, distance: null, triggered_closed: null, triggered_now: null, as_of: null },
          ],
        }],
      }],
    };
    renderApp("/segnali");
    expect(await screen.findByText("dati incompleti")).toBeInTheDocument();
    const list = await expand(user, "STR-009");
    expect(within(item(list, "ZZZ")).getByText("dati non disponibili")).toBeInTheDocument();
    expect(within(item(list, "ZZZ")).getByText("⚪ lontano")).toBeInTheDocument();
  });

  it("marks the Sperimentatore's code strategies «sperimentale» / «new»", async () => {
    const sym = { symbol: "AAPL", last: "190", indicator: null, value_closed: null, value_now: null, threshold: null, direction: null, distance: null, triggered_closed: true, triggered_now: true, as_of: "2026-11-16T00:00:00Z" };
    current = {
      as_of: "2026-11-16T15:00:00Z",
      portfolios: [{
        portfolio_id: "lab", portfolio_name: "Laboratorio",
        strategies: [
          { ref: "LAB-3", name: "Tre giorni in salita", type: "lab", params: {}, timeframe: "1d", status: "ok", lab_status: "sperimentale", symbols: [sym] },
          { ref: "LAB-1", name: "Rimbalzo dopo il calo", type: "lab", params: {}, timeframe: "1d", status: "ok", lab_status: "new", symbols: [{ ...sym, symbol: "MSFT" }] },
        ],
      }],
    };
    renderApp("/segnali");
    const lab3 = await screen.findByRole("button", { name: /LAB-3/ });
    expect(within(lab3).getByText("sperimentale")).toBeInTheDocument();
    expect(within(lab3).getByText("codice dello Sperimentatore")).toBeInTheDocument();
    expect(within(screen.getByRole("button", { name: /LAB-1/ })).getByText("new")).toBeInTheDocument();
  });

  it("shows strategies without portfolio as plain text and small values with more decimals", async () => {
    const user = userEvent.setup();
    current = {
      as_of: "2026-11-16T15:00:00Z",
      portfolios: [{
        portfolio_id: null, portfolio_name: null,
        strategies: [{
          ref: "STR-010", name: "Breakout FX", type: "breakout", params: { lookback: 20 }, timeframe: "1d", status: "ok",
          symbols: [
            { symbol: "EURUSD", last: "1.0842", indicator: "max 20", value_closed: "1.0812", value_now: "1.0842", threshold: "1.0875", direction: "above", distance: "0.0033", triggered_closed: false, triggered_now: false, as_of: "2026-11-16T14:59:00Z" },
          ],
        }],
      }],
    };
    renderApp("/segnali");
    expect(await screen.findByRole("button", { name: /Senza portafoglio/ })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "apri il portafoglio" })).not.toBeInTheDocument();
    const list = await expand(user, "STR-010");
    expect(within(list).getByText("max 20 1,0842 — sotto 1,0875: nessun segnale (manca 0,0033)")).toBeInTheDocument();
  });

  it("filters by portfolio, symbol and active signals only", async () => {
    const user = userEvent.setup();
    current = {
      ...signals,
      portfolios: [
        { ...signals.portfolios[0], portfolio_code: "CRE" },
        { portfolio_id: "p2", portfolio_name: "Prudente", portfolio_code: "PRU", strategies: [{ ...signals.portfolios[0].strategies[0], ref: "STR-050" }] },
      ],
    };
    renderApp("/segnali");
    expect(await screen.findByText("Segnali attivi adesso (4)")).toBeInTheDocument();
    await user.selectOptions(screen.getByRole("combobox", { name: "Portafoglio" }), "p2");
    expect(screen.queryByText("Crescita · CRE")).not.toBeInTheDocument();
    expect(screen.getByText("Prudente · PRU")).toBeInTheDocument();
    expect(screen.getByText("Segnali attivi adesso (2)")).toBeInTheDocument();
    await user.selectOptions(screen.getByRole("combobox", { name: "Portafoglio" }), "");
    await user.type(screen.getByRole("textbox", { name: "Cerca simbolo" }), "msf");
    expect(screen.getByText("Segnali attivi adesso (0)")).toBeInTheDocument();
    const list = screen.getByRole("list", { name: "Segnali STR-001" }); // opened by the search
    expect(within(list).getByText("MSFT")).toBeInTheDocument();
    expect(within(list).queryByText("AAPL")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /STR-002/ })).not.toBeInTheDocument();
    await user.clear(screen.getByRole("textbox", { name: "Cerca simbolo" }));
    await user.click(screen.getByRole("checkbox", { name: "Solo segnali attivi" }));
    const only = screen.getByRole("list", { name: "Segnali STR-050" });
    expect(within(only).getByText("AAPL")).toBeInTheDocument();
    expect(within(only).queryByText("TSLA")).not.toBeInTheDocument();
    await user.type(screen.getByRole("textbox", { name: "Cerca simbolo" }), "zzz");
    expect(screen.getByText("Nessun simbolo corrisponde ai filtri")).toBeInTheDocument();
  });

  it("shows the empty state", async () => {
    current = { as_of: "2026-11-16T15:00:00Z", portfolios: [] };
    renderApp("/segnali");
    expect(await screen.findByText("Nessuna strategia approvata")).toBeInTheDocument();
  });

  it("refreshes once a minute", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    renderApp("/segnali");
    expect(await screen.findByRole("button", { name: /Crescita/ })).toBeInTheDocument();
    expect(fetches).toBe(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(SIGNALS_REFRESH_MS - 1000);
    });
    expect(fetches).toBe(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(fetches).toBe(2);
  });

  it("is listed in the sidebar after Portafogli", async () => {
    renderApp("/segnali");
    const nav = await screen.findByRole("navigation", { name: "Navigazione principale" });
    const labels = within(nav).getAllByRole("link").map((a) => a.textContent);
    expect(labels.indexOf("Segnali")).toBe(labels.indexOf("Portafogli") + 1);
  });

  describe("lavoro in giornata", () => {
    const trig = (over: Partial<IntradayTrigger>): IntradayTrigger => ({
      id: 1, created_at: "2026-11-27T15:16:00Z", portfolio_id: "p1", portfolio_name: "Crescita", strategy_ref: "STR-003",
      strategy_name: "RSI veloce", symbol: "AAPL", rule: "entry", timeframe: "15m", bar_close: "2026-11-27T15:15:00Z",
      value: "28.4", threshold: "30", price: "190.1", rule_text: "RSI 14 sotto 30", outcome: "woken", issue_ident: null, error: null, ...over,
    });
    const withIntraday: SignalsResponse = {
      ...signals,
      portfolios: [{
        ...signals.portfolios[0],
        strategies: [
          { ...signals.portfolios[0].strategies[0], intraday: false },
          { ...signals.portfolios[0].strategies[0], ref: "STR-003", name: "RSI veloce", timeframe: "15m", intraday: true },
        ],
      }],
    };

    it("filters the strategies to the intraday ones and marks them", async () => {
      current = withIntraday;
      const user = userEvent.setup();
      renderApp("/segnali");
      expect(await screen.findByRole("button", { name: /STR-001/ })).toBeInTheDocument();
      const day = await expand(user, "STR-003");
      expect(within(day).getAllByText("in giornata").length).toBeGreaterThan(0);
      await user.click(screen.getByRole("checkbox", { name: "Solo in giornata" }));
      expect(screen.queryByRole("button", { name: /STR-001/ })).not.toBeInTheDocument();
      expect(screen.getByRole("list", { name: "Segnali STR-003" })).toBeInTheDocument();
    });

    it("lists the latest triggers with the outcome in plain words", async () => {
      triggers = [
        trig({ id: 3, outcome: "capped", symbol: "MSFT" }),
        trig({ id: 2, outcome: "telegram", symbol: "NVDA", rule: "exit", rule_text: "RSI 14 sopra 70" }),
        trig({ id: 1, outcome: "woken" }),
      ];
      renderApp("/segnali");
      const table = await screen.findByRole("table", { name: "Ultimi scatti" });
      const rows = within(table).getAllByRole("row");
      expect(within(rows[1]).getByText("MSFT")).toBeInTheDocument();
      expect(within(rows[1]).getByText("saltato per tetto")).toBeInTheDocument();
      expect(within(rows[2]).getByText("solo Telegram")).toBeInTheDocument();
      expect(within(rows[2]).getByText("uscita")).toBeInTheDocument();
      expect(within(rows[3]).getByText("compito aperto")).toBeInTheDocument();
      expect(within(rows[3]).getByText("entrata")).toBeInTheDocument();
      expect(within(rows[3]).getByText("Crescita")).toBeInTheDocument();
      expect(within(rows[3]).getByText(/RSI veloce/)).toBeInTheDocument();
      expect(within(rows[3]).getByText("28,40 / 30,00")).toBeInTheDocument();
    });
  });
});
