import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it } from "vitest";
import type { EquityHistory, EquityHistoryGoalLine } from "@/api/hooks/equityHistory";
import { PortfolioTrendCard } from "@/components/PortfolioTrendCard";
import { gainPoints, goalTrajectory, headline } from "@/lib/totalTrend";
import { createQueryClient } from "@/queryClient";
import { charts } from "@/test/lightweightCharts";

const T0 = "2026-12-01T00:01:00Z";
const T1 = "2026-12-02T23:01:00Z";
const NOW = "2026-12-04T10:00:00Z";
const sec = (iso: string) => Date.parse(iso) / 1000;

function portfolio(id: string, name: string, values: [string, string, string], inTotals = true) {
  const [a, b, c] = values;
  const change = (Number(c) - Number(a)).toFixed(2);
  return {
    id,
    name,
    in_totals: inTotals,
    series: [
      { ts: T0, equity_eur: a },
      { ts: T1, equity_eur: b },
      { ts: NOW, equity_eur: c },
    ],
    first_eur: a,
    last_eur: c,
    change_eur: change,
    change_pct: ((Number(change) / Number(a)) * 100).toFixed(2),
    goal: null,
  };
}

/** The portfolio's own goal: +4% over December, 25% of it elapsed (+20 € expected). */
function ownGoal(over: Partial<EquityHistoryGoalLine> = {}): EquityHistoryGoalLine {
  return {
    goal_id: "g9",
    name: "Dicembre",
    horizon: "month",
    scope: "portfolio",
    portfolio_id: "p1",
    kind: "min",
    benchmark: null,
    target_pct: "4",
    period_start: "2026-11-30T23:00:00Z",
    period_end: "2026-12-31T23:00:00Z",
    base_eur: "2000.00",
    target_eur: "2080.00",
    current_eur: "2030.00",
    pct: "1.50",
    elapsed_pct: "25.00",
    pace: [
      { ts: "2026-11-30T23:00:00Z", eur: "0.00" },
      { ts: NOW, eur: "20.00" },
    ],
    ...over,
  };
}

function history(over: Partial<EquityHistory> = {}): EquityHistory {
  return {
    range: "goal",
    start: "2026-11-30T23:00:00Z",
    end: NOW,
    goal_pct: null,
    portfolios: [portfolio("p1", "Aggressivo", ["2000.00", "2010.00", "2030.00"])],
    goals: [ownGoal()],
    benchmarks: {},
    focus_goal_id: "g9",
    ...over,
  };
}

let current: EquityHistory = history();
const requests: URLSearchParams[] = [];
const server = setupServer(
  http.get("*/api/portfolios/equity-history", ({ request }) => {
    const qs = new URL(request.url).searchParams;
    requests.push(qs);
    return HttpResponse.json({ ...current, range: qs.get("range") });
  }),
);
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => {
  server.resetHandlers();
  current = history();
  requests.length = 0;
  charts.length = 0;
});
afterAll(() => server.close());

function renderCard(id = "p1") {
  return render(
    <QueryClientProvider client={createQueryClient()}>
      <PortfolioTrendCard portfolioId={id} />
    </QueryClientProvider>,
  );
}

describe("totalTrend for one portfolio", () => {
  it("a portfolio out of the totals still has its gain and headline (not the «Totale»)", () => {
    const h = history({ portfolios: [portfolio("r1", "Reale", ["500.00", "490.00", "480.50"], false)], goals: [], focus_goal_id: null });
    const mine = h.portfolios;
    expect(gainPoints(mine).map((p) => p.v)).toEqual([0, -10, -19.5]);
    expect(headline(h, "1m", { portfolios: mine, scope: "portfolio" })).toEqual({ gain_eur: -19.5, gain_pct: -3.9, since: "negli ultimi 30 giorni", goal: null });
    // the dashboard's «Totale» leaves it out
    expect(headline(h, "1m")).toBeNull();
  });

  it("its own goal: the pace on its scale, the gap from the goal's own figures", () => {
    const h = history();
    const mine = h.portfolios;
    const head = headline(h, "goal", { portfolios: mine, scope: "portfolio" })!;
    expect(head.gain_eur).toBe(30);
    expect(head.since).toBe("dal 01/12 (inizio obiettivo)");
    expect(head.goal).toMatchObject({ name: "Dicembre", expected_pct: 1, expected_eur: 20, gap_eur: 10 });
    const traj = goalTrajectory(h, h.goals![0], gainPoints(mine), mine);
    expect(traj.at(-1)).toEqual({ t: Date.parse(NOW), v: 20 });
    // a total goal is not this page's focus
    expect(headline(history({ goals: [ownGoal({ scope: "total", portfolio_id: null })] }), "goal", { portfolios: mine, scope: "portfolio" })!.goal).toBeNull();
  });
});

describe("PortfolioTrendCard", () => {
  it("with its own goal: «Obiettivo» by default, the gain in € and AVANTI, the pace dashed", async () => {
    renderCard();
    expect(await screen.findByTestId("trend-headline")).toHaveTextContent("Portafoglio: +30,00 € (+1,50%) dal 01/12 (inizio obiettivo)");
    expect(requests[0].get("range")).toBe("goal");
    expect(requests[0].get("portfolio_id")).toBe("p1");
    expect(screen.getByRole("button", { name: "Obiettivo" })).toHaveAttribute("aria-pressed", "true");
    const goal = screen.getByTestId("trend-goal");
    expect(goal).toHaveTextContent("Obiettivo oggi: +1,00% (+20,00 €) → AVANTI di 10,00 €");
    expect(within(goal).getByText(/AVANTI/)).toHaveClass("text-gain");
    expect(goal).toHaveTextContent("Dicembre: +4,00% entro il 31/12");
    // no ranking on the portfolio page
    expect(screen.queryByRole("list", { name: "Classifica dei portafogli" })).toBeNull();

    await waitFor(() => expect(charts.at(-1)?.series.length).toBe(2));
    const [gain, line] = charts.at(-1)!.series;
    expect(gain.type).toBe("Baseline");
    expect(gain.data).toEqual([
      { time: sec(T0), value: 0 },
      { time: sec(T1), value: 10 },
      { time: sec(NOW), value: 30 },
    ]);
    expect(line.options.lineStyle).toBe(2);
    expect((line.data.at(-1) as { value: number }).value).toBe(20);
  });

  it("without its own goal (out of the totals, or only in the total goal): last 30 days, no goal line", async () => {
    current = history({ portfolios: [portfolio("r1", "Reale", ["500.00", "490.00", "480.50"], false)], goals: [], focus_goal_id: null });
    renderCard("r1");
    expect(await screen.findByTestId("trend-headline")).toHaveTextContent("Portafoglio: -19,50 € (-3,90%) negli ultimi 30 giorni");
    expect(screen.queryByRole("button", { name: "Obiettivo" })).toBeNull();
    expect(screen.getByRole("button", { name: "1m" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByTestId("trend-goal")).toBeNull();
    await waitFor(() => expect(charts.at(-1)?.series.length).toBe(1));

    await userEvent.click(screen.getByRole("button", { name: "1s" }));
    await waitFor(() => expect(screen.getByTestId("trend-headline")).toHaveTextContent("negli ultimi 7 giorni"));
    expect(requests.at(-1)!.get("range")).toBe("1w");
    expect(screen.getByRole("button", { name: "1s" })).toHaveAttribute("aria-pressed", "true");
  });

  it("behind its goal: red INDIETRO", async () => {
    current = history({ goals: [ownGoal({ pace: [{ ts: "2026-11-30T23:00:00Z", eur: "0" }, { ts: NOW, eur: "45.00" }] })] });
    renderCard();
    const goal = await screen.findByTestId("trend-goal");
    expect(goal).toHaveTextContent("INDIETRO di 15,00 €");
    expect(within(goal).getByText(/INDIETRO/)).toHaveClass("text-loss");
  });

  it("empty and error states", async () => {
    current = history({ portfolios: [{ ...portfolio("p1", "Aggressivo", ["1", "1", "1"]), series: [], first_eur: null, last_eur: null, change_eur: null, change_pct: null }] });
    const { unmount } = renderCard();
    expect(await screen.findByText("Nessun dato nel periodo")).toBeInTheDocument();
    unmount();
    server.use(http.get("*/api/portfolios/equity-history", () => HttpResponse.json({ code: "INTERNAL", message: "x" }, { status: 500 })));
    renderCard();
    expect(await screen.findByText("Impossibile caricare l'andamento", {}, { timeout: 5000 })).toBeInTheDocument();
  });
});
