import { act, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClientProvider } from "@tanstack/react-query";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { MemoryRouter } from "react-router-dom";
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import type { RecentExecution, RecentExecutions as Body } from "@/api/types";
import type { LiveEvent } from "@/lib/ws";
import { createQueryClient } from "@/queryClient";
import { NOT_COMPUTABLE, RecentExecutions } from "./RecentExecutions";

const live = vi.hoisted(() => ({ handlers: new Set<(e: unknown) => void>(), status: "open" as string }));
vi.mock("@/lib/ws", async () => {
  const { useEffect, useRef } = await import("react");
  return {
    useLiveSocket: () => ({ socket: null, status: live.status }),
    useLiveMessage: (type: string, handler: (e: unknown) => void) => {
      const ref = useRef(handler);
      ref.current = handler;
      useEffect(() => {
        if (type !== "event") return;
        const call = (e: unknown) => ref.current(e);
        live.handlers.add(call);
        return () => void live.handlers.delete(call);
      }, [type]);
    },
  };
});

function emit(event: LiveEvent) {
  act(() => live.handlers.forEach((h) => h(event)));
}

const base: RecentExecution = {
  kind: "filled", order_id: "o1", portfolio_id: "p1", portfolio_name: "Conto reale", real: true,
  ts: "2026-12-10T09:00:00Z", side: "buy", symbol: "AAPL", currency: "USD", qty: "10", price: "200",
  value: "2000.00", notional: null, closes: false, realized_pnl: null, realized_pnl_eur: null,
  realized_pnl_pct: null, trade_key: "o1", reject_code: null, reject_message: null,
};
const gain: RecentExecution = {
  ...base, order_id: "o2", ts: "2026-12-10T10:00:00Z", side: "sell", qty: "4", price: "219", value: "876.00",
  closes: true, realized_pnl: "76.00", realized_pnl_eur: "60.80", realized_pnl_pct: "9.50",
};
const partialLoss: RecentExecution = {
  ...base, order_id: "o3", ts: "2026-12-10T11:00:00Z", side: "sell", qty: "6", price: "179", value: "1074.00",
  closes: true, realized_pnl: "-126.00", realized_pnl_eur: "-100.80", realized_pnl_pct: "-10.50",
};
const unknown: RecentExecution = {
  ...base, order_id: "o4", ts: "2026-12-10T12:00:00Z", side: "sell", symbol: "NVDA", qty: "3", price: "99", value: "297.00",
  closes: true, trade_key: "o4",
};
const rejected: RecentExecution = {
  ...base, kind: "rejected", order_id: "o5", ts: "2026-12-10T13:00:00Z", qty: "1", price: "150", value: null,
  trade_key: null, reject_code: "INSUFFICIENT_CASH", reject_message: "liquidità insufficiente",
};

let body: Body = { portfolio_ids: ["p1"], items: [] };
let fetches = 0;
let asked = "";
const server = setupServer(
  http.get("*/api/dashboard/recent-executions", ({ request }) => {
    fetches += 1;
    asked = new URL(request.url).search;
    return HttpResponse.json(body);
  }),
);
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => {
  server.resetHandlers();
  body = { portfolio_ids: ["p1"], items: [] };
  fetches = 0;
  live.handlers.clear();
  live.status = "open";
});
afterAll(() => server.close());

function renderCard() {
  return render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter>
        <RecentExecutions />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function rowOf(list: HTMLElement, i: number) {
  return within(list).getAllByRole("listitem")[i];
}

describe("RecentExecutions («Ultimi eseguiti»)", () => {
  it("empty state", async () => {
    renderCard();
    expect(await screen.findByText("Nessun eseguito ancora")).toBeInTheDocument();
    expect(screen.getByText("Ultimi eseguiti")).toBeInTheDocument();
    expect(asked).toBe("?limit=15");
  });

  it("lists the loaded rows newest first, with portfolio, REALE, side, qty, price, value and link", async () => {
    body = { portfolio_ids: ["p1"], items: [gain, base] };
    renderCard();
    const list = await screen.findByRole("list", { name: "Ultimi eseguiti" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(2);
    const buy = rowOf(list, 1);
    expect(buy).toHaveTextContent("Conto reale");
    expect(buy).toHaveTextContent("🔴 REALE");
    expect(buy).toHaveTextContent(/acquisto\s*AAPL\s*10\s*@ 200,00 \$\s*= 2\.000,00 \$/);
    expect(within(buy).queryByTestId("result")).toBeNull(); // an opening buy has no result
    expect(within(buy).getByRole("link", { name: /Dettaglio ordine AAPL/ })).toHaveAttribute("href", "/diario-operazioni/o1");
    expect(rowOf(list, 0)).toHaveTextContent(/vendita\s*AAPL\s*4/);
  });

  it("buy and sell read at a glance: a coloured pill and border each, no inner scrollbar", async () => {
    body = { portfolio_ids: ["p1"], items: [gain, base] };
    renderCard();
    const list = await screen.findByRole("list", { name: "Ultimi eseguiti" });
    expect(within(rowOf(list, 1)).getByTestId("side")).toHaveAttribute("data-side", "buy");
    expect(within(rowOf(list, 0)).getByTestId("side")).toHaveAttribute("data-side", "sell");
    expect(rowOf(list, 1).className).toContain("border-l-sky-500");
    expect(rowOf(list, 0).className).toContain("border-l-amber-500");
    expect(list.className).not.toMatch(/overflow|max-h/);
  });

  it("a gain: green, ▲ «guadagno», € and %", async () => {
    body = { portfolio_ids: ["p1"], items: [gain] };
    renderCard();
    const result = await screen.findByTestId("result");
    expect(result).toHaveAttribute("data-result", "gain");
    expect(result).toHaveClass("text-gain");
    expect(result).toHaveTextContent("▲ guadagno +60,80 € (+9,50%)");
  });

  it("a loss on a partial sell: red, ▼ «perdita», € and %", async () => {
    body = { portfolio_ids: ["p1"], items: [partialLoss] };
    renderCard();
    const result = await screen.findByTestId("result");
    expect(result).toHaveAttribute("data-result", "loss");
    expect(result).toHaveClass("text-loss");
    expect(result).toHaveTextContent(/▼ perdita -100,80 € \(-10,50%\)/);
  });

  it("without a FX rate: the result in the instrument currency", async () => {
    body = { portfolio_ids: ["p1"], items: [{ ...gain, realized_pnl_eur: null }] };
    renderCard();
    expect(await screen.findByTestId("result")).toHaveTextContent("guadagno +76,00 $");
  });

  it("unknown cost basis: «—» with «risultato non calcolabile»", async () => {
    body = { portfolio_ids: ["p1"], items: [unknown] };
    renderCard();
    const result = await screen.findByTestId("result");
    expect(result).toHaveTextContent("—");
    expect(result).toHaveAttribute("title", NOT_COMPUTABLE);
    expect(result).toHaveAccessibleName(NOT_COMPUTABLE);
  });

  it("a rejected order: red, destructive badge, its reason, linked to its portfolio", async () => {
    body = { portfolio_ids: ["p1"], items: [rejected, base] };
    renderCard();
    const list = await screen.findByRole("list", { name: "Ultimi eseguiti" });
    const row = rowOf(list, 0);
    expect(row).toHaveClass("text-loss");
    expect(row).toHaveAttribute("data-kind", "rejected");
    const badge = within(row).getByText("Rifiutato");
    expect(badge.className).toMatch(/bg-loss/); // the destructive variant
    expect(row).toHaveTextContent("liquidità insufficiente");
    expect(within(row).queryByTestId("result")).toBeNull();
    expect(within(row).getByRole("link")).toHaveAttribute("href", "/portafogli/p1");
    expect(rowOf(list, 1)).not.toHaveClass("text-loss");
  });

  it("live: a fill or reject of its portfolios refetches (the new row on top); others do not", async () => {
    body = { portfolio_ids: ["p1"], items: [base] };
    renderCard();
    await screen.findByRole("list", { name: "Ultimi eseguiti" });
    const before = fetches;
    emit({ type: "order.filled", portfolio_id: "other" });
    emit({ type: "order.canceled", portfolio_id: "p1" });
    emit({ type: "order.accepted", portfolio_id: "p1" });
    await act(() => new Promise((r) => setTimeout(r, 100)));
    expect(fetches).toBe(before);
    body = { portfolio_ids: ["p1"], items: [gain, base] };
    emit({ type: "order.filled", portfolio_id: "p1" });
    await waitFor(() => expect(within(screen.getByRole("list", { name: "Ultimi eseguiti" })).getAllByRole("listitem")).toHaveLength(2));
    expect(rowOf(screen.getByRole("list", { name: "Ultimi eseguiti" }), 0)).toHaveTextContent("guadagno");
    body = { portfolio_ids: ["p1"], items: [rejected, gain, base] };
    emit({ type: "order.rejected", portfolio_id: "p1" });
    await waitFor(() => expect(rowOf(screen.getByRole("list", { name: "Ultimi eseguiti" }), 0)).toHaveTextContent("Rifiutato"));
  });

  it("keeps at most 15 rows", async () => {
    body = { portfolio_ids: ["p1"], items: Array.from({ length: 20 }, (_, i) => ({ ...base, order_id: `o${i}` })) };
    renderCard();
    const list = await screen.findByRole("list", { name: "Ultimi eseguiti" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(15);
  });
});
