import { describe, expect, it } from "vitest";
import type { Forecast } from "@/api/hooks/neurographLab";
import { fanLines, futureTimes, pctOf } from "@/lib/neurographLab";

const FRI = Date.UTC(2026, 10, 27) / 1000; // Friday 27/11/2026

function forecast(steps: [string, string, string][]): Forecast {
  return {
    symbol: "AAPL", timeframe: "1d", horizon: steps.length, model: "har_eventi", as_of: "", last_close: "100",
    bars_used: 600, sigma_pct: "2.00", range80_pct: ["-2.56", "2.56"], range80_price: ["97.4", "102.6"],
    steps: steps.map(([q10, q50, q90], i) => ({ step: i + 1, price: { q10, q50, q90 } })), events: [], note: "",
  };
}

describe("futureTimes", () => {
  it("skips the weekend for equities, not for crypto", () => {
    const day = 86_400;
    expect(futureTimes(FRI, 2, "1d", "us_equity")).toEqual([FRI + 3 * day, FRI + 4 * day]);
    expect(futureTimes(FRI, 2, "1d", "crypto")).toEqual([FRI + day, FRI + 2 * day]);
    expect(futureTimes(FRI, 2, "1h", "us_equity")).toEqual([FRI + 3600, FRI + 7200]);
  });
});

describe("fanLines", () => {
  const candles = [{ time: FRI, open: 99, high: 101, low: 98, close: 100, volume: 0 }];
  it("starts every line at the last close", () => {
    const f = fanLines(candles, forecast([["98", "100", "102"], ["97", "100", "103"]]), "1d", "us_equity");
    expect(f.q10.map((p) => p.value)).toEqual([100, 98, 97]);
    expect(f.q90.map((p) => p.value)).toEqual([100, 102, 103]);
    expect(f.q50[0].time).toBe(FRI);
  });
  it("draws nothing without a forecast or with a broken step", () => {
    expect(fanLines(candles, null, "1d", "us_equity").q50).toEqual([]);
    expect(fanLines(candles, forecast([["x", "100", "102"]]), "1d", "us_equity").q10).toEqual([]);
  });
});

it("pctOf", () => {
  expect(pctOf("0.326")).toBe("33 %");
  expect(pctOf("nope")).toBe("—");
});
