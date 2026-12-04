import { describe, expect, it } from "vitest";
import { readPalette } from "@/lib/chartTheme";
import { equitySeries, toSeriesData, type SeriesPoint } from "@/lib/equityHistory";
import { gainPoints, totalGainPoints } from "@/lib/totalTrend";
import type { ChartLine } from "@/lib/lineChart";
import { REAL_HISTORY } from "@/test/fixtures/equityHistory";

/** What Lightweight Charts accepts: finite values, times strictly ascending (no duplicates). */
function expectChartable(series: { key: string; data: SeriesPoint[]; priceLine?: { price: number } }[]) {
  for (const s of series) {
    expect(s.data.length, s.key).toBeGreaterThan(0);
    s.data.forEach((p, i) => {
      expect(Number.isFinite(p.value), `${s.key}[${i}] value ${p.value}`).toBe(true);
      expect(Number.isInteger(p.time), `${s.key}[${i}] time ${p.time}`).toBe(true);
      if (i > 0) expect(p.time, `${s.key}[${i}] time`).toBeGreaterThan(s.data[i - 1].time);
    });
    if (s.priceLine) expect(Number.isFinite(s.priceLine.price), `${s.key} price line`).toBe(true);
  }
}

describe("the real responses (2h, 6h, 12h, 1d) as «Andamento» data", () => {
  for (const [range, data] of Object.entries(REAL_HISTORY)) {
    it(`${range}: the Totale and each portfolio's gain are finite, times ascending and unique`, () => {
      const total = toSeriesData(totalGainPoints(data));
      expect(total.length).toBeGreaterThan(0);
      expectChartable([{ key: "total", data: total }]);
      expect(total[0].value).toBe(0);
      for (const p of data.portfolios) {
        const own = toSeriesData(gainPoints([p]));
        expectChartable([{ key: p.id, data: own }]);
        expect(own[own.length - 1].value).toBeCloseTo(Number(p.change_eur), 2);
      }
    });
  }
});

describe("toSeriesData / equitySeries guards", () => {
  it("drops non-finite points, sorts, one point per second (the last wins)", () => {
    expect(
      toSeriesData([
        { t: 3_000, v: 3 },
        { t: 1_000, v: Number.NaN },
        { t: Number.NaN, v: 1 },
        { t: 2_000, v: 2 },
        { t: 2_400, v: 2.4 },
        { t: 1_000, v: Number.POSITIVE_INFINITY },
      ]),
    ).toEqual([
      { time: 2, value: 2.4 },
      { time: 3, value: 3 },
    ]);
  });
  it("a line with no finite point is not a series (no price line at a made-up 0)", () => {
    const lines: ChartLine[] = [
      { key: "a", label: "A", color: "#10b981", points: [{ t: 1_000, v: 1 }] },
      { key: "g", label: "G", color: "#f59e0b", points: [{ t: 1_000, v: Number.NaN }], reference: true },
    ];
    expect(equitySeries(lines, readPalette(), false).map((s) => s.key)).toEqual(["a"]);
  });
});
