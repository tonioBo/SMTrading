import { QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { MemoryRouter } from "react-router-dom";
import { afterAll, afterEach, beforeAll, describe, expect, it } from "vitest";
import type { EquityHistory, EquityHistoryGoalLine } from "@/api/hooks/equityHistory";
import { TotalTrendCard } from "@/components/TotalTrendCard";
import { createQueryClient } from "@/queryClient";
import { charts } from "@/test/lightweightCharts";
import { countedPortfolios, gainPoints, goalTrajectory, headline, interpolate, netPortfolios, ranking, realPortfolios, totalGainPoints, trendTip } from "@/lib/totalTrend";

const T0 = "2026-11-23T00:01:00Z";
const T1 = "2026-11-30T00:01:00Z";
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

function goalLine(over: Partial<EquityHistoryGoalLine> = {}): EquityHistoryGoalLine {
  return {
    goal_id: "g1",
    name: "Mensile +5%",
    horizon: "custom",
    scope: "total",
    portfolio_id: null,
    kind: "min",
    benchmark: null,
    target_pct: "5.00",
    period_start: "2026-11-22T23:00:00Z",
    period_end: "2026-12-22T23:00:00Z",
    base_eur: "30000.00",
    target_eur: "31500.00",
    current_eur: "30071.00",
    pct: "0.24",
    elapsed_pct: "40.00",
    pace: [
      { ts: "2026-11-22T23:00:00Z", eur: "0.00" },
      { ts: "2026-11-29T23:00:00Z", eur: "300.00" },
      { ts: NOW, eur: "600.00" },
    ],
    ...over,
  };
}

function history(over: Partial<EquityHistory> = {}): EquityHistory {
  return {
    range: "goal",
    start: "2026-11-22T23:00:00Z",
    end: NOW,
    goal_pct: null,
    portfolios: [
      portfolio("p1", "Prudente", ["10000.00", "9990.00", "9988.00"]),
      portfolio("p2", "Moderato", ["10000.00", "10030.00", "10052.00"]),
      portfolio("p3", "Aggressivo", ["10000.00", "10010.00", "10031.00"]),
      portfolio("tw", "Gemello · Moderato", ["10000.00", "10100.00", "10200.00"], false),
    ],
    goals: [goalLine()],
    benchmarks: {},
    focus_goal_id: "g1",
    ...over,
  };
}

/** Owner 09/12, only the real accounts: the two real-money portfolios, out of the totals,
 * Alpaca with a 4,30 € deposit between its 2nd and 3rd point (its 4,20 € change is a loss
 * of 0,10 € once the deposit is taken out), no goal. */
function realOnly(over: Partial<EquityHistory> = {}): EquityHistory {
  return history({
    portfolios: [
      { ...portfolio("r1", "Portafoglio Reale Alpaca", ["92.36", "92.40", "96.56"], false), real: true, flows: [{ ts: "2026-12-01T10:00:00Z", eur: "4.30" }], flows_eur: "4.30" },
      { ...portfolio("r2", "Portafoglio Reale Italia", ["500.00", "499.00", "498.13"], false), real: true, flows: [], flows_eur: "0.00" },
    ],
    goals: [],
    focus_goal_id: null,
    ...over,
  });
}

let current: EquityHistory = history();
const requests: string[] = [];
const server = setupServer(
  http.get("*/api/portfolios/equity-history", ({ request }) => {
    const range = new URL(request.url).searchParams.get("range") ?? "";
    requests.push(range);
    return HttpResponse.json({ ...current, range });
  }),
);
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => {
  server.resetHandlers();
  current = history();
  requests.length = 0;
  charts.length = 0;
  localStorage.clear();
});
afterAll(() => server.close());

function renderCard() {
  return render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter>
        <TotalTrendCard />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("totalTrend", () => {
  it("the gain of the counted portfolios only, in € since the range start", () => {
    expect(totalGainPoints(history())).toEqual([
      { t: Date.parse(T0), v: 0 },
      { t: Date.parse(T1), v: 30 },
      { t: Date.parse(NOW), v: 71 },
    ]);
  });

  it("the goal's pace from the chart's first point, shifted to the range's base", () => {
    const data = history();
    const gain = totalGainPoints(data);
    const line = goalTrajectory(data, data.goals![0], gain);
    expect(line[0].t).toBe(Date.parse(T0));
    expect(line[0].v).toBeCloseTo(1.82, 2); // 61 minutes into the first week's straight line
    expect(line.at(-1)).toEqual({ t: Date.parse(NOW), v: 600 });
    // a range starting 1 000 € lower (portfolios at 9 000): the goal line starts 1 000 € up
    const lower = history({ portfolios: history().portfolios.map((p) => ({ ...p, series: [{ ts: T0, equity_eur: "9666.67" }, ...p.series.slice(1)] })) });
    expect(goalTrajectory(lower, lower.goals![0], totalGainPoints(lower)).at(-1)!.v).toBeCloseTo(1600, 0);
    expect(goalTrajectory(data, null, gain)).toEqual([]);
    expect(interpolate(line, Date.parse("2026-01-01T00:00:00Z"))).toBeNull();
  });

  it("headline over the goal's period: the goal's own figures, where it says we should be and the gap", () => {
    const h = headline(history(), "goal")!;
    expect(h.gain_eur).toBe(71);
    expect(h.gain_pct).toBe(0.24);
    expect(h.since).toBe("dal 23/11 (inizio obiettivo)");
    expect(h.goal).toMatchObject({ expected_pct: 2, expected_eur: 600, gap_eur: -529, target_pct: 5 });
    const other = headline(history(), "1w")!;
    expect(other.gain_eur).toBe(71);
    expect(other.gain_pct).toBeCloseTo(0.2367, 3);
    expect(other.since).toBe("negli ultimi 7 giorni");
    expect(headline(history({ goals: [], focus_goal_id: null }), "goal")!.goal).toBeNull();
  });

  it("ranking: best first, one scale, losses left of the zero axis", () => {
    const { rows, axis } = ranking(history());
    expect(rows.map((r) => [r.name, r.change_eur])).toEqual([
      ["Moderato", 52],
      ["Aggressivo", 31],
      ["Prudente", -12],
    ]);
    expect(axis).toBeCloseTo((12 / 64) * 100, 6);
    expect(rows[0]).toMatchObject({ left: axis });
    expect(rows[0].width).toBeCloseTo((52 / 64) * 100, 6);
    expect(rows[2].left + rows[2].width).toBeCloseTo(axis, 6);
    expect(ranking(history({ portfolios: [portfolio("p2", "Moderato", ["1", "2", "3"])] })).axis).toBe(0);
  });

  it("a real-money portfolio is never summed, even when flagged in the totals, and is ranked apart", () => {
    const real = { ...portfolio("r1", "Portafoglio Reale Italia", ["500.00", "520.00", "540.00"]), real: true };
    const data = history({ portfolios: [...history().portfolios, real] });
    expect(countedPortfolios(data).map((p) => p.id)).toEqual(["p1", "p2", "p3"]);
    expect(totalGainPoints(data).at(-1)).toEqual({ t: Date.parse(NOW), v: 71 });
    expect(realPortfolios(data).map((p) => p.id)).toEqual(["r1"]);
    expect(ranking(data).rows.map((r) => r.id)).toEqual(["p2", "p3", "p1"]);
    expect(ranking(data, realPortfolios(data)).rows.map((r) => [r.id, r.change_eur])).toEqual([["r1", 40]]);
  });

  it("net of deposits and withdrawals: a deposit is not a gain, on the chart from its time on", () => {
    const data = realOnly();
    const net = netPortfolios(realPortfolios(data));
    expect(net.map((p) => [p.id, p.change_eur, p.change_pct])).toEqual([
      ["r1", "-0.10", "-0.11"],
      ["r2", "-1.87", "-0.37"],
    ]);
    expect(gainPoints(realPortfolios(data), { net: true })).toEqual([
      { t: Date.parse(T0), v: 0 },
      { t: Date.parse(T1), v: -0.96 },
      { t: Date.parse(NOW), v: -1.97 },
    ]);
    // without flows (an older server, or no rate): the plain change
    const plain = netPortfolios([{ ...realPortfolios(data)[0], flows: undefined, flows_eur: undefined }]);
    expect(plain[0].change_eur).toBe("4.20");
    const h = headline(data, "1m", { portfolios: net })!;
    expect(h.gain_eur).toBe(-1.97);
    expect(h.gain_pct).toBeCloseTo((-1.97 / 592.36) * 100, 6);
  });

  it("tooltip: total, goal and gap at the nearest point", () => {
    const data = history();
    const gain = totalGainPoints(data);
    const tip = trendTip(gain, goalTrajectory(data, data.goals![0], gain), Date.parse(NOW))!;
    expect(tip).toEqual({ total: 71, goal: 600, gap: -529 });
    expect(trendTip(gain, [], Date.parse(NOW))).toEqual({ total: 71, goal: null, gap: null });
  });
});

describe("TotalTrendCard", () => {
  it("opens on the goal's period: headline, behind the goal, one baseline series plus the dashed goal", async () => {
    renderCard();
    const head = await screen.findByTestId("trend-headline");
    expect(head).toHaveTextContent("Totale: +71,00 € (+0,24%) dal 23/11 (inizio obiettivo)");
    const goal = screen.getByTestId("trend-goal");
    expect(goal).toHaveTextContent("Obiettivo oggi: +2,00% (+600,00 €) → INDIETRO di 529,00 €");
    expect(within(goal).getByText(/INDIETRO/)).toHaveClass("text-loss");
    expect(goal).toHaveTextContent("Mensile +5%: +5,00% entro il 22/12");
    expect(requests[0]).toBe("goal");
    expect(screen.getByRole("button", { name: "Obiettivo" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByRole("button", { name: "€" })).toBeNull();

    await screen.findByTestId("total-trend-chart");
    await waitFor(() => expect(charts.at(-1)?.series.length).toBe(2));
    const [total, line] = charts.at(-1)!.series;
    expect(total.type).toBe("Baseline");
    expect(total.options.baseValue).toEqual({ type: "price", price: 0 });
    expect(total.data).toEqual([
      { time: sec(T0), value: 0 },
      { time: sec(T1), value: 30 },
      { time: sec(NOW), value: 71 },
    ]);
    expect(total.priceLines.map((l) => l.options.price)).toEqual([0]);
    expect(line.type).toBe("Line");
    expect(line.options.lineStyle).toBe(2);
    expect((line.data.at(-1) as { value: number }).value).toBe(600);

    act(() => charts.at(-1)!.moveCrosshair(sec(NOW)));
    const tip = await screen.findByRole("tooltip");
    expect(tip).toHaveTextContent("04/12");
    expect(tip).toHaveTextContent("Totale+71,00 €");
    expect(tip).toHaveTextContent("Obiettivo+600,00 €");
    expect(tip).toHaveTextContent("Scarto-529,00 €");
  });

  it("ahead of the goal: green «AVANTI»", async () => {
    current = history({ goals: [goalLine({ pace: [{ ts: "2026-11-22T23:00:00Z", eur: "0" }, { ts: NOW, eur: "50.00" }], elapsed_pct: "3.33" })] });
    renderCard();
    const goal = await screen.findByTestId("trend-goal");
    expect(goal).toHaveTextContent("→ AVANTI di 21,00 €");
    expect(within(goal).getByText(/AVANTI/)).toHaveClass("text-gain");
  });

  it("no active total goal: no goal line, no goal series", async () => {
    current = history({ goals: [], focus_goal_id: null });
    renderCard();
    await waitFor(() => expect(screen.getByTestId("trend-headline")).toHaveTextContent("Totale: +71,00 € (+0,24%) negli ultimi 3 mesi"));
    expect(screen.queryByTestId("trend-goal")).toBeNull();
    await waitFor(() => expect(charts.at(-1)?.series.length).toBe(1));
    expect(charts.at(-1)!.series[0].type).toBe("Baseline");
  });

  it("«Portafogli»: counted portfolios best first, linked, the loss as a red bar", async () => {
    renderCard();
    const list = await screen.findByRole("list", { name: "Classifica dei portafogli" });
    const rows = within(list).getAllByTestId("trend-rank-row");
    expect(rows.map((r) => within(r).getByRole("link").textContent)).toEqual(["Moderato", "Aggressivo", "Prudente"]);
    expect(within(rows[0]).getByRole("link")).toHaveAttribute("href", "/portafogli/p2");
    expect(rows[0]).toHaveTextContent("+52,00 €+0,52%");
    expect(rows[2]).toHaveTextContent("-12,00 €-0,12%");
    const bars = within(list).getAllByTestId("trend-rank-bar");
    expect(bars[0]).toHaveClass("bg-gain");
    expect(bars[2]).toHaveClass("bg-loss");
    expect(parseFloat(bars[2].style.left)).toBeCloseTo(0, 6);
    expect(parseFloat(bars[0].style.left)).toBeCloseTo((12 / 64) * 100, 4);
    expect(screen.queryByText("Gemello · Moderato")).toBeNull();
  });

  it("«Conti reali»: the real-money portfolios ranked apart, linked, marked REALE, out of the «Totale»", async () => {
    current = history({
      portfolios: [
        ...history().portfolios,
        { ...portfolio("r1", "Portafoglio Reale Alpaca", ["92.36", "92.61", "91.84"], false), real: true },
        { ...portfolio("r2", "Portafoglio Reale Italia", ["500.00", "500.00", "500.00"], false), real: true },
      ],
    });
    renderCard();
    const list = await screen.findByRole("list", { name: "Conti reali" });
    const rows = within(list).getAllByTestId("trend-real-row");
    expect(rows.map((r) => within(r).getByRole("link").textContent)).toEqual(["Portafoglio Reale Italia", "Portafoglio Reale Alpaca"]);
    expect(within(rows[1]).getByRole("link")).toHaveAttribute("href", "/portafogli/r1");
    expect(rows[1]).toHaveTextContent("-0,52 €");
    expect(screen.getByTestId("trend-real")).toHaveTextContent("REALE");
    expect(screen.getByTestId("trend-real")).toHaveTextContent("non sommati nel totale");
    const counted = within(screen.getByRole("list", { name: "Classifica dei portafogli" })).getAllByTestId("trend-rank-row");
    expect(counted).toHaveLength(3);
    expect(screen.getByTestId("trend-headline")).toHaveTextContent("+71,00 €");
  });

  it("no real-money portfolio: no «Conti reali» section", async () => {
    renderCard();
    await screen.findByRole("list", { name: "Classifica dei portafogli" });
    expect(screen.queryByTestId("trend-real")).toBeNull();
  });

  it("another range: the gain since its start, the goal line still from the goal", async () => {
    renderCard();
    await screen.findByTestId("trend-headline");
    await userEvent.click(screen.getByRole("button", { name: "1s" }));
    await waitFor(() => expect(screen.getByTestId("trend-headline")).toHaveTextContent("negli ultimi 7 giorni"));
    expect(requests.at(-1)).toBe("1w");
    expect(screen.getByTestId("trend-headline")).toHaveTextContent("+71,00 € (+0,24%)");
    expect(screen.getByTestId("trend-goal")).toHaveTextContent("INDIETRO di 529,00 €");
  });

  it("only real accounts (owner 09/12): «Conti reali» headline net of deposits, their chart, their bars marked REALE", async () => {
    current = realOnly();
    renderCard();
    await waitFor(() => expect(screen.getByTestId("trend-headline")).toHaveTextContent("Conti reali: -1,97 € (-0,33%) negli ultimi 3 mesi"));
    const head = screen.getByTestId("trend-headline");
    expect(head).toHaveTextContent("REALE");
    expect(within(head).getByText(/-1,97/)).toHaveClass("text-loss");
    expect(screen.queryByText(/^Totale/)).toBeNull();
    expect(screen.queryByRole("list", { name: "Classifica dei portafogli" })).toBeNull();
    const list = screen.getByRole("list", { name: "Conti reali" });
    const rows = within(list).getAllByTestId("trend-real-row");
    expect(rows.map((r) => within(r).getByRole("link").textContent)).toEqual(["Portafoglio Reale Alpaca", "Portafoglio Reale Italia"]);
    expect(rows[0]).toHaveTextContent("-0,10 €-0,11%");
    expect(screen.getByTestId("trend-real")).toHaveTextContent("REALE");
    expect(screen.getByTestId("trend-real")).not.toHaveTextContent("non sommati nel totale");
    expect(screen.getByText(/depositi e prelievi esclusi/)).toBeInTheDocument();
    await waitFor(() => expect(charts.at(-1)?.series.length).toBe(1));
    expect(charts.at(-1)!.series[0].data.at(-1)).toEqual({ time: sec(NOW), value: -1.97 });
  });

  it("no goal: no «Obiettivo» button, the last 3 months (owner 13/12) pressed and asked for", async () => {
    current = realOnly();
    renderCard();
    await screen.findByTestId("trend-headline");
    await waitFor(() => expect(screen.queryByRole("button", { name: "Obiettivo" })).toBeNull());
    expect(screen.getByRole("button", { name: "3m" })).toHaveAttribute("aria-pressed", "true");
    await waitFor(() => expect(requests.at(-1)).toBe("3m"));
    await userEvent.click(screen.getByRole("button", { name: "tutto" }));
    await waitFor(() => expect(screen.getByTestId("trend-headline")).toHaveTextContent("dall'inizio"));
    expect(requests.at(-1)).toBe("all");
  });

  it("with a goal and counted portfolios the «Obiettivo» button stays and opens the card", async () => {
    renderCard();
    await screen.findByTestId("trend-headline");
    expect(screen.getByRole("button", { name: "Obiettivo" })).toHaveAttribute("aria-pressed", "true");
    expect(requests).toEqual(["goal"]);
  });

  it("empty and error states", async () => {
    current = history({ portfolios: [] });
    const { unmount } = renderCard();
    expect(await screen.findByText("Nessun dato nel periodo")).toBeInTheDocument();
    unmount();
    server.use(http.get("*/api/portfolios/equity-history", () => HttpResponse.json({ code: "INTERNAL", message: "x" }, { status: 500 })));
    renderCard();
    expect(await screen.findByText("Impossibile caricare l'andamento", {}, { timeout: 5000 })).toBeInTheDocument();
  });

  it("revisione 15/12 (1·I8): remembers that no goal was offered, so the next opening asks once", async () => {
    current = realOnly();
    const { unmount } = renderCard();
    await screen.findByTestId("trend-headline");
    await waitFor(() => expect(requests.at(-1)).toBe("3m"));
    unmount();
    requests.length = 0;
    renderCard();
    await screen.findByTestId("trend-headline");
    expect(screen.getByRole("button", { name: "3m" })).toHaveAttribute("aria-pressed", "true");
    expect(requests).toEqual(["3m"]);
  });

  it("revisione 15/12 (1·I8): keeps the chart while another range loads", async () => {
    current = realOnly();
    let release: () => void = () => undefined;
    renderCard();
    await screen.findByTestId("trend-headline");
    await waitFor(() => expect(requests.at(-1)).toBe("3m"));
    server.use(
      http.get("*/api/portfolios/equity-history", async ({ request }) => {
        const range = new URL(request.url).searchParams.get("range") ?? "";
        requests.push(range);
        await new Promise<void>((r) => (release = r));
        return HttpResponse.json({ ...current, range });
      }),
    );
    await userEvent.click(screen.getByRole("button", { name: "tutto" }));
    await waitFor(() => expect(requests.at(-1)).toBe("all"));
    expect(screen.getByTestId("trend-headline")).toBeInTheDocument();
    expect(screen.queryByText("Caricamento…")).toBeNull();
    release();
    await waitFor(() => expect(screen.getByTestId("trend-headline")).toHaveTextContent("dall'inizio"));
  });
});
