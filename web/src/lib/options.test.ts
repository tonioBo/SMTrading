import { describe, expect, it } from "vitest";
import { optionFacts, toOptionQty } from "@/lib/options";

describe("options helpers", () => {
  it("turns contracts into share-equivalents (1 contract = 100)", () => {
    expect(toOptionQty(2)).toBe("200");
    expect(toOptionQty("3")).toBe("300");
    expect(toOptionQty(0)).toBeNull();
    expect(toOptionQty("1,5")).toBeNull();
    expect(toOptionQty("x")).toBeNull();
  });

  it("computes premium, maximum loss and breakeven of a buy", () => {
    expect(optionFacts({ right: "call", strike: "200", price: "4.2", contracts: 2 })).toEqual({ premium: "840", maxLoss: "840", breakeven: "204.2" });
    expect(optionFacts({ right: "put", strike: "200", price: "4.2", contracts: 1 })).toEqual({ premium: "420", maxLoss: "420", breakeven: "195.8" });
  });
});
