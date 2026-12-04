/**
 * The portfolio page's «Andamento» on the real Lightweight Charts (not the stand-in of
 * src/test): jsdom has no canvas, so a 2D context that draws nothing. Real responses of
 * «Portafoglio Sfida» (out of the totals, with its own goal), every range loaded on its
 * click (the chart unmounts while loading: the former «6h» crash), the goal's pace
 * dashed over «Obiettivo».
 */
import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, expect, it, vi } from "vitest";
import type { EquityHistory } from "@/api/hooks/equityHistory";
import { PortfolioTrendCard } from "@/components/PortfolioTrendCard";
import { createQueryClient } from "@/queryClient";
import { REAL_HISTORY } from "@/test/fixtures/equityHistory";

vi.unmock("lightweight-charts");

const SFIDA = "3c9006da-9333-4636-a824-477e537d6aad";

function noopContext(): CanvasRenderingContext2D {
  const known: Record<string, unknown> = {
    measureText: (t: string) => ({ width: t.length * 6, actualBoundingBoxAscent: 8, actualBoundingBoxDescent: 2 }),
    getImageData: () => ({ data: new Uint8ClampedArray(4) }),
    createLinearGradient: () => ({ addColorStop: () => {} }),
    getLineDash: () => [],
  };
  return new Proxy(known, {
    get: (t, k) => (typeof k === "string" && k in t ? t[k] : () => {}),
    set: (t, k, v) => {
      if (typeof k === "string") t[k] = v;
      return true;
    },
  }) as unknown as CanvasRenderingContext2D;
}

/** The response for Sfida alone: its series and its own goal (the focus, with a pace). */
function sfida(range: string): EquityHistory {
  const base = REAL_HISTORY[(range === "goal" ? "1d" : range) as keyof typeof REAL_HISTORY] ?? REAL_HISTORY["1d"];
  const goal = base.goals!.find((g) => g.portfolio_id === SFIDA)!;
  const pace = [
    { ts: goal.period_start, eur: "0.00" },
    { ts: base.end, eur: "26.00" },
  ];
  return { ...base, range: range as EquityHistory["range"], portfolios: base.portfolios.filter((p) => p.id === SFIDA), goals: [{ ...goal, current_eur: "1012.00", pct: "1.20", elapsed_pct: "65.00", pace }], focus_goal_id: goal.goal_id };
}

const server = setupServer(
  http.get("*/api/portfolios/equity-history", async ({ request }) => {
    const qs = new URL(request.url).searchParams;
    expect(qs.get("portfolio_id")).toBe(SFIDA);
    await new Promise((r) => setTimeout(r, 5));
    return HttpResponse.json(sfida(qs.get("range") ?? "goal"));
  }),
);
const restore: (() => void)[] = [];
beforeAll(() => {
  server.listen({ onUnhandledRequest: "error" });
  const getContext = HTMLCanvasElement.prototype.getContext;
  HTMLCanvasElement.prototype.getContext = noopContext as unknown as typeof getContext;
  const matchMedia = window.matchMedia;
  window.matchMedia = ((query: string) => ({ matches: false, media: query, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} })) as unknown as typeof matchMedia;
  restore.push(() => (HTMLCanvasElement.prototype.getContext = getContext), () => (window.matchMedia = matchMedia));
});
afterEach(() => server.resetHandlers());
afterAll(() => {
  server.close();
  restore.forEach((r) => r());
});

it("switches Obiettivo → 2h → 6h → 12h → 1g on the real library without an error", async () => {
  const errors: unknown[] = [];
  const onError = (e: ErrorEvent) => errors.push(e.error);
  window.addEventListener("error", onError);
  const logged = vi.spyOn(console, "error").mockImplementation(() => {});
  try {
    render(
      <QueryClientProvider client={createQueryClient()}>
        <PortfolioTrendCard portfolioId={SFIDA} />
      </QueryClientProvider>,
    );
    await screen.findByTestId("total-trend-chart", {}, { timeout: 5000 });
    expect(screen.getByTestId("trend-goal")).toHaveTextContent(/(AVANTI|INDIETRO) di/);
    for (const label of ["2h", "6h", "12h", "1g", "Obiettivo", "6h"]) {
      await userEvent.click(screen.getByRole("button", { name: label }));
      await screen.findByRole("button", { name: label, pressed: true });
      await screen.findByTestId("total-trend-chart", {}, { timeout: 5000 });
      expect(screen.queryByText("Grafico non disponibile")).toBeNull();
    }
    expect(errors).toEqual([]);
    expect(logged).not.toHaveBeenCalled();
  } finally {
    logged.mockRestore();
    window.removeEventListener("error", onError);
  }
});
