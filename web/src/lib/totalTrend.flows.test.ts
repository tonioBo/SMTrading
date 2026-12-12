import { describe, expect, it } from "vitest";
import type { EquityHistoryPortfolio } from "@/api/hooks/equityHistory";
import { gainPoints } from "@/lib/totalTrend";

const pf = (
  id: string,
  series: [string, string][],
  flows: [string, string][] = [],
): EquityHistoryPortfolio =>
  ({
    id,
    name: id,
    in_totals: false,
    real: true,
    series: series.map(([ts, equity_eur]) => ({ ts, equity_eur })),
    first_eur: series[0][1],
    last_eur: series[series.length - 1][1],
    change_eur: null,
    change_pct: null,
    goal: null,
    flows: flows.map(([ts, eur]) => ({ ts, eur })),
    flows_eur: flows.reduce((s, [, e]) => s + Number(e), 0).toFixed(2),
  }) as unknown as EquityHistoryPortfolio;

describe("gainPoints net of the flows", () => {
  it("takes a deposit off only from the portfolio's own first point that holds it (owner 12/12: no fake -43 € dip)", () => {
    // RIT: deposit at 08:49, its next snapshot at 08:52:50.42; REA has a point at 08:52:50.38 in between
    const rit = pf(
      "RIT",
      [
        ["2026-12-12T08:47:42Z", "636.83"],
        ["2026-12-12T08:52:50.420Z", "679.14"],
      ],
      [["2026-12-12T08:49:48Z", "43.15"]],
    );
    const rea = pf("REA", [
      ["2026-12-12T08:47:42Z", "604.11"],
      ["2026-12-12T08:52:50.380Z", "604.09"],
    ]);
    const points = gainPoints([rit, rea], { net: true });
    expect(points.map((p) => p.v)).toEqual([0, -0.02, -0.86]);
  });
});
