import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { MemoryRouter } from "react-router-dom";
import { afterAll, afterEach, beforeAll, describe, expect, it } from "vitest";
import { OptionChain } from "@/components/markets/OptionChain";
import { createQueryClient } from "@/queryClient";
import { commonHandlers } from "@/test/handlers";

const side = (symbol: string, bid: string, ask: string, itm: boolean) => ({
  symbol, bid, ask, mid: null, spread_pct: "4.88", last: null, iv: "0.3", delta: "0.5", gamma: null, theta: null, vega: null, rho: null,
  greeks_source: "alpaca", open_interest: 10, itm, standard: true, tradable: true, indicative: true,
});
const CHAIN = {
  underlying: "AAPL", expiry: "2027-01-15", dte: 38, spot: "202", feed: "indicative", indicative: true,
  rows: [
    { strike: "200", call: side("AAPL270115C00200000", "4", "4.2", true), put: side("AAPL270115P00200000", "2", "2.1", false) },
    { strike: "205", call: side("AAPL270115C00205000", "1.9", "2", false), put: side("AAPL270115P00205000", "4.5", "4.7", true) },
  ],
};

let previews: unknown[] = [];
let orders: unknown[] = [];
const server = setupServer(
  http.get("*/api/options/AAPL/expirations", () => HttpResponse.json({ underlying: "AAPL", expirations: [{ date: "2027-01-15", dte: 38 }, { date: "2027-02-19", dte: 73 }] })),
  http.get("*/api/options/AAPL/chain", () => HttpResponse.json(CHAIN)),
  http.get("*/api/portfolios", () =>
    HttpResponse.json([
      { id: "p1", name: "Opzioni prova", base_currency: "EUR", options_enabled: true },
      { id: "p2", name: "Altro", base_currency: "EUR", options_enabled: false },
    ]),
  ),
  http.post("*/api/portfolios/p1/orders/preview", async ({ request }) => {
    previews.push(await request.json());
    return HttpResponse.json({ ok: true, code: null, message: null, estimated_price: "4.2", estimated_notional_eur: "672", estimated_fee: { rule_id: "f", amount: "0.08", currency: "USD" }, estimated_fx_fee_eur: null, buying_power_after_eur: "9000", real: false, currency: "EUR" });
  }),
  http.post("*/api/portfolios/p1/orders", async ({ request }) => {
    orders.push(await request.json());
    return HttpResponse.json({ id: "o1" });
  }),
  ...commonHandlers,
);
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => {
  server.resetHandlers();
  previews = [];
  orders = [];
});
afterAll(() => server.close());

function setup() {
  const user = userEvent.setup();
  render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
        <OptionChain underlying="AAPL" />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { user };
}

describe("OptionChain", () => {
  it("renders calls | strike | puts with the ITM side highlighted", async () => {
    setup();
    const table = await screen.findByRole("table", { name: /Catena delle opzioni/ });
    const headers = within(table).getAllByRole("columnheader").map((h) => h.textContent);
    expect(headers.indexOf("Strike")).toBeGreaterThan(headers.indexOf("Call denaro"));
    expect(headers.indexOf("Put denaro")).toBeGreaterThan(headers.indexOf("Strike"));
    const row200 = within(table).getByRole("row", { name: /200/ });
    expect(within(row200).getByTestId("call-side")).toHaveAttribute("data-itm", "true");
    expect(within(row200).getByTestId("put-side")).toHaveAttribute("data-itm", "false");
    expect(screen.getByText(/prezzi indicativi/i)).toBeInTheDocument();
  });

  it("opens the order form in option mode from an ask, with the limit pre-filled", async () => {
    const { user } = setup();
    await user.click(await screen.findByRole("button", { name: "Compra call 200 a 4,2" }));
    const dialog = await screen.findByRole("dialog", { name: /Ordine su opzione/ });
    expect(within(dialog).getByLabelText("Prezzo limite (per azione)")).toHaveValue("4,2");
    expect(within(dialog).queryByLabelText("Quantità")).not.toBeInTheDocument();
    const contracts = within(dialog).getByLabelText("Contratti");
    await user.clear(contracts);
    await user.type(contracts, "2");
    expect(within(dialog).getByText(/Premio totale/).parentElement).toHaveTextContent("840");
    expect(within(dialog).getByText(/Pareggio a scadenza/).parentElement).toHaveTextContent("204,2");
    await user.click(within(dialog).getByRole("button", { name: "Anteprima" }));
    await waitFor(() => expect(previews).toHaveLength(1));
    expect(previews[0]).toEqual({ symbol: "AAPL270115C00200000", side: "buy", type: "limit", tif: "day", qty: "200", limit_price: "4.2" });
    await user.click(within(dialog).getByRole("button", { name: "Invia" }));
    await waitFor(() => expect(orders).toHaveLength(1));
  });

  it("refuses a missing limit to open", async () => {
    const { user } = setup();
    await user.click(await screen.findByRole("button", { name: "Compra call 200 a 4,2" }));
    const dialog = await screen.findByRole("dialog", { name: /Ordine su opzione/ });
    await user.clear(within(dialog).getByLabelText("Prezzo limite (per azione)"));
    await user.click(within(dialog).getByRole("button", { name: "Anteprima" }));
    expect(await within(dialog).findByText("Per aprire serve un prezzo limite")).toBeInTheDocument();
    expect(previews).toHaveLength(0);
  });
});
