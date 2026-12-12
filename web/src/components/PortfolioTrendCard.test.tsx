import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it } from "vitest";
import type {
  EquityHistory,
  EquityHistoryGoalLine,
} from "@/api/hooks/equityHistory";
import { PortfolioTrendCard } from "@/components/PortfolioTrendCard";
import {
  gainPoints,
  goalTrajectory,
  headline,
  netPortfolios,
  portfolioTrend,
  realPortfolios,
} from "@/lib/totalTrend";
import { createQueryClient } from "@/queryClient";
import { charts } from "@/test/lightweightCharts";

const T0 = "2026-12-01T00:01:00Z";
const T1 = "2026-12-02T23:01:00Z";
const NOW = "2026-12-04T10:00:00Z";
const sec = (iso: string) => Date.parse(iso) / 1000;

function portfolio(
  id: string,
  name: string,
  values: [string, string, string],
  inTotals = true,
) {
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
function ownGoal(
  over: Partial<EquityHistoryGoalLine> = {},
): EquityHistoryGoalLine {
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
    portfolios: [
      portfolio("p1", "Aggressivo", ["2000.00", "2010.00", "2030.00"]),
    ],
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
    const h = history({
      portfolios: [
        portfolio("r1", "Reale", ["500.00", "490.00", "480.50"], false),
      ],
      goals: [],
      focus_goal_id: null,
    });
    const mine = h.portfolios;
    expect(gainPoints(mine).map((p) => p.v)).toEqual([0, -10, -19.5]);
    expect(headline(h, "1m", { portfolios: mine, scope: "portfolio" })).toEqual(
      {
        gain_eur: -19.5,
        gain_pct: -3.9,
        since: "negli ultimi 30 giorni",
        goal: null,
      },
    );
    // the dashboard's «Totale» leaves it out
    expect(headline(h, "1m")).toBeNull();
  });

  it("its own goal: the pace on its scale, the gap from the goal's own figures", () => {
    const h = history();
    const mine = h.portfolios;
    const head = headline(h, "goal", { portfolios: mine, scope: "portfolio" })!;
    expect(head.gain_eur).toBe(30);
    expect(head.since).toBe("dal 01/12 (inizio obiettivo)");
    expect(head.goal).toMatchObject({
      name: "Dicembre",
      expected_pct: 1,
      expected_eur: 20,
      gap_eur: 10,
    });
    const traj = goalTrajectory(h, h.goals![0], gainPoints(mine), mine);
    expect(traj.at(-1)).toEqual({ t: Date.parse(NOW), v: 20 });
    // a total goal is not this page's focus
    expect(
      headline(
        history({ goals: [ownGoal({ scope: "total", portfolio_id: null })] }),
        "goal",
        { portfolios: mine, scope: "portfolio" },
      )!.goal,
    ).toBeNull();
  });
});

describe("portfolioTrend: net of deposits and withdrawals (owner 09/12)", () => {
  /** A real account: 4,61 € deposited at T1, so of its +4,20 € only −0,41 € is gain. */
  const alpaca = () => ({
    ...portfolio("ra", "Reale Alpaca", ["100.00", "104.61", "104.20"], false),
    real: true,
    flows: [{ ts: T1, eur: "4.61" }],
    flows_eur: "4.61",
  });
  const italia = () => ({
    ...portfolio("ri", "Reale Italia", ["200.00", "199.00", "198.13"], false),
    real: true,
    flows: [],
    flows_eur: "0.00",
  });

  it("without its own goal: the change and the chart less the flows, the flows apart", () => {
    const h = history({
      portfolios: [alpaca()],
      goals: [],
      focus_goal_id: null,
    });
    const v = portfolioTrend(h, "1m", "ra");
    expect(v.net).toBe(true);
    expect(v.flows).toEqual({ eur: 4.61, kind: "deposit" });
    expect(v.head!.gain_eur).toBe(-0.41);
    expect(v.head!.gain_pct).toBeCloseTo(-0.41, 6);
    expect(v.gain.map((p) => p.v)).toEqual([0, 0, -0.41]);
    expect(v.goal).toEqual([]);
  });

  it("the two real accounts' cards sum to the dashboard's «Conti reali» over the same range", () => {
    const h = history({
      portfolios: [alpaca(), italia()],
      goals: [],
      focus_goal_id: null,
    });
    const home = headline(h, "1w", {
      portfolios: netPortfolios(realPortfolios(h)),
    })!;
    const cards = ["ra", "ri"].map(
      (id) =>
        portfolioTrend(
          { ...h, portfolios: h.portfolios.filter((p) => p.id === id) },
          "1w",
          id,
        ).head!.gain_eur,
    );
    expect(cards).toEqual([-0.41, -1.87]);
    expect(Math.round((cards[0] + cards[1]) * 100) / 100).toBe(home.gain_eur);
    expect(home.gain_eur).toBe(-2.28);
  });

  it("with its own goal: net of the flows too, as the goal now measures it (owner 11/12)", () => {
    const h = history({
      portfolios: [
        {
          ...portfolio("p1", "Aggressivo", ["2000.00", "2010.00", "2030.00"]),
          flows: [{ ts: T1, eur: "10.00" }],
          flows_eur: "10.00",
        },
      ],
      goals: [
        ownGoal({ flows_eur: "10.00", change_eur: "20.00", pct: "0.99" }),
      ],
    });
    const v = portfolioTrend(h, "1m", "p1");
    expect(v.net).toBe(true);
    expect(v.flows).toEqual({ eur: 10, kind: "deposit" });
    expect(v.head!.gain_eur).toBe(20);
    expect(v.gain.map((p) => p.v)).toEqual([0, 0, 20]);
    // over the goal's range: the goal's own net change, and the gap from it
    const g = portfolioTrend(h, "goal", "p1");
    expect(g.head!.gain_eur).toBe(20);
    expect(g.head!.goal).toMatchObject({ expected_eur: 20, gap_eur: 0 });
  });

  it("an older server (no flows) or a currency without a rate: the plain change, not called net", () => {
    for (const flows_eur of [undefined, null]) {
      const h = history({
        portfolios: [
          {
            ...portfolio("r1", "Reale", ["500.00", "490.00", "480.50"], false),
            flows_eur,
          },
        ],
        goals: [],
        focus_goal_id: null,
      });
      const v = portfolioTrend(h, "1m", "r1");
      expect(v.net).toBe(false);
      expect(v.head!.gain_eur).toBe(-19.5);
    }
  });

  it("withdrawals, and both", () => {
    const out = {
      ...portfolio("r1", "Reale", ["500.00", "490.00", "480.50"], false),
      flows: [{ ts: T1, eur: "-20.00" }],
      flows_eur: "-20.00",
    };
    expect(
      portfolioTrend(
        history({ portfolios: [out], goals: [], focus_goal_id: null }),
        "1m",
        "r1",
      ).flows,
    ).toEqual({ eur: -20, kind: "withdrawal" });
    const both = {
      ...out,
      flows: [
        { ts: T1, eur: "-20.00" },
        { ts: NOW, eur: "5.00" },
      ],
      flows_eur: "-15.00",
    };
    expect(
      portfolioTrend(
        history({ portfolios: [both], goals: [], focus_goal_id: null }),
        "1m",
        "r1",
      ).flows,
    ).toEqual({ eur: -15, kind: "both" });
  });
});

describe("PortfolioTrendCard", () => {
  it("with its own goal: «Obiettivo» by default, the gain in € and AVANTI, the pace dashed", async () => {
    renderCard();
    expect(await screen.findByTestId("trend-headline")).toHaveTextContent(
      "Portafoglio: +30,00 € (+1,50%) dal 01/12 (inizio obiettivo)",
    );
    expect(requests[0].get("range")).toBe("goal");
    expect(requests[0].get("portfolio_id")).toBe("p1");
    expect(screen.getByRole("button", { name: "Obiettivo" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    const goal = screen.getByTestId("trend-goal");
    expect(goal).toHaveTextContent(
      "Obiettivo oggi: +1,00% (+20,00 €) → AVANTI di 10,00 €",
    );
    expect(within(goal).getByText(/AVANTI/)).toHaveClass("text-gain");
    expect(goal).toHaveTextContent("Dicembre: +4,00% entro il 31/12");
    // no ranking on the portfolio page
    expect(
      screen.queryByRole("list", { name: "Classifica dei portafogli" }),
    ).toBeNull();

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
    current = history({
      portfolios: [
        portfolio("r1", "Reale", ["500.00", "490.00", "480.50"], false),
      ],
      goals: [],
      focus_goal_id: null,
    });
    renderCard("r1");
    expect(await screen.findByTestId("trend-headline")).toHaveTextContent(
      "Portafoglio: -19,50 € (-3,90%) negli ultimi 30 giorni",
    );
    expect(screen.queryByRole("button", { name: "Obiettivo" })).toBeNull();
    expect(screen.getByRole("button", { name: "1m" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(screen.queryByTestId("trend-goal")).toBeNull();
    await waitFor(() => expect(charts.at(-1)?.series.length).toBe(1));

    await userEvent.click(screen.getByRole("button", { name: "1s" }));
    await waitFor(() =>
      expect(screen.getByTestId("trend-headline")).toHaveTextContent(
        "negli ultimi 7 giorni",
      ),
    );
    expect(requests.at(-1)!.get("range")).toBe("1w");
    expect(screen.getByRole("button", { name: "1s" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("a real account without its own goal: net of the deposit, said so, the deposit on its own line", async () => {
    current = history({
      portfolios: [
        {
          ...portfolio(
            "ra",
            "Reale Alpaca",
            ["100.00", "104.61", "104.20"],
            false,
          ),
          real: true,
          flows: [{ ts: T1, eur: "4.61" }],
          flows_eur: "4.61",
        },
      ],
      goals: [],
      focus_goal_id: null,
    });
    renderCard("ra");
    expect(await screen.findByTestId("trend-headline")).toHaveTextContent(
      "Portafoglio: -0,41 € (-0,41%) negli ultimi 30 giorni",
    );
    expect(screen.getByTestId("trend-flows")).toHaveTextContent(
      "depositi nel periodo: +4,61 €",
    );
    expect(
      screen.getByText("al netto di depositi e prelievi"),
    ).toBeInTheDocument();
    expect(screen.queryByText(/include depositi e prelievi/)).toBeNull();
    await waitFor(() => expect(charts.at(-1)?.series.length).toBe(1));
    expect(
      charts.at(-1)!.series[0].data.map((d) => (d as { value: number }).value),
    ).toEqual([0, 0, -0.41]);
  });

  it("net with no flows in the range: no flows line", async () => {
    current = history({
      portfolios: [
        {
          ...portfolio(
            "ri",
            "Reale Italia",
            ["200.00", "199.00", "198.13"],
            false,
          ),
          real: true,
          flows: [],
          flows_eur: "0.00",
        },
      ],
      goals: [],
      focus_goal_id: null,
    });
    renderCard("ri");
    expect(await screen.findByTestId("trend-headline")).toHaveTextContent(
      "Portafoglio: -1,87 €",
    );
    expect(
      screen.getByText("al netto di depositi e prelievi"),
    ).toBeInTheDocument();
    expect(screen.queryByTestId("trend-flows")).toBeNull();
  });

  it("with its own goal: net of the deposit, as the goal (owner 11/12)", async () => {
    current = history({
      portfolios: [
        {
          ...portfolio("p1", "Aggressivo", ["2000.00", "2010.00", "2030.00"]),
          flows: [{ ts: T1, eur: "10.00" }],
          flows_eur: "10.00",
        },
      ],
      goals: [
        ownGoal({ flows_eur: "10.00", change_eur: "20.00", pct: "0.99" }),
      ],
    });
    renderCard();
    expect(await screen.findByTestId("trend-headline")).toHaveTextContent(
      "Portafoglio: +20,00 €",
    );
    expect(
      screen.getByText("al netto di depositi e prelievi"),
    ).toBeInTheDocument();
    expect(screen.getByTestId("trend-flows")).toHaveTextContent(
      "depositi nel periodo: +10,00 €",
    );
  });

  it("behind its goal: red INDIETRO", async () => {
    current = history({
      goals: [
        ownGoal({
          pace: [
            { ts: "2026-11-30T23:00:00Z", eur: "0" },
            { ts: NOW, eur: "45.00" },
          ],
        }),
      ],
    });
    renderCard();
    const goal = await screen.findByTestId("trend-goal");
    expect(goal).toHaveTextContent("INDIETRO di 15,00 €");
    expect(within(goal).getByText(/INDIETRO/)).toHaveClass("text-loss");
  });

  it("empty and error states", async () => {
    current = history({
      portfolios: [
        {
          ...portfolio("p1", "Aggressivo", ["1", "1", "1"]),
          series: [],
          first_eur: null,
          last_eur: null,
          change_eur: null,
          change_pct: null,
        },
      ],
    });
    const { unmount } = renderCard();
    expect(
      await screen.findByText("Nessun dato nel periodo"),
    ).toBeInTheDocument();
    unmount();
    server.use(
      http.get("*/api/portfolios/equity-history", () =>
        HttpResponse.json({ code: "INTERNAL", message: "x" }, { status: 500 }),
      ),
    );
    renderCard();
    expect(
      await screen.findByText(
        "Impossibile caricare l'andamento",
        {},
        { timeout: 5000 },
      ),
    ).toBeInTheDocument();
  });
});
