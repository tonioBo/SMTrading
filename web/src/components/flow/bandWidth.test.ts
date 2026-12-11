import { describe, expect, it } from "vitest";
import { BAND_MAX_PX, bandWidth } from "./RiverCanvas";

// Matteo 10/12: the always-busy prices/history flows were «troppo ciccioni» on the TV and on
// the web river: the busiest band is capped thin and the others are not dwarfed by it.
describe("bandWidth", () => {
  it("never wider than BAND_MAX_PX, however busy, on a tall screen", () => {
    expect(bandWidth(500, 500, 2000, 1)).toBeLessThanOrEqual(BAND_MAX_PX + 1.5);
  });
  it("a quiet link is a thin line", () => {
    expect(bandWidth(0, 50, 900, 1)).toBe(1.5);
  });
  it("a link with a hundredth of the top traffic is still a visible share of it (square root)", () => {
    const top = bandWidth(100, 100, 900, 1);
    const small = bandWidth(1, 100, 900, 1);
    expect(small - 1.5).toBeCloseTo((top - 1.5) / 10, 5);
  });
  it("the fit shrinks it further", () => {
    expect(bandWidth(10, 10, 900, 0.5)).toBeLessThan(bandWidth(10, 10, 900, 1));
  });
});
