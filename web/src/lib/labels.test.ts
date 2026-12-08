import { describe, expect, it } from "vitest";
import { assetClassLabel } from "./labels";

describe("assetClassLabel", () => {
  it("names the option class in Italian", () => {
    expect(assetClassLabel("us_option")).toBe("Opzioni USA");
    expect(assetClassLabel("us_equity")).toBe("Azioni USA");
  });
});
