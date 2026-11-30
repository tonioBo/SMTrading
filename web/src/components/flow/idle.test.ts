import { describe, expect, it } from "vitest";
import { IDLE_GAP_MS, IDLE_LEAD_MS, idleJump, skipLabel } from "./idle";

const at = (iso: string) => Date.parse(iso);

describe("the replay without empty stretches", () => {
  const T = at("2026-11-30T08:00:00Z");
  const H = 3_600_000;

  it("jumps to just before the next event when the wait would be long on screen", () => {
    // 2 h ahead at 10×: 720 s of screen → jump to 4 s (0.4 s × 10) before it
    expect(idleJump(T, T + 2 * H, 10, T + 3 * H, T + 3 * H)).toBe(T + 2 * H - IDLE_LEAD_MS * 10);
    // at 300× the lead is 2 minutes of real time
    expect(idleJump(T, T + 2 * H, 300, T + 3 * H, T + 3 * H)).toBe(T + 2 * H - IDLE_LEAD_MS * 300);
  });

  it("plays on when the next event is close on screen", () => {
    expect(idleJump(T, T + 30_000, 60, T + H, T + H)).toBeNull(); // 0.5 s of screen
    const edge = T + IDLE_GAP_MS * 10 + IDLE_LEAD_MS * 10; // exactly the gap: no jump
    expect(idleJump(T, edge, 10, T + H, T + H)).toBeNull();
    expect(idleJump(T, edge + 10, 10, T + H, T + H)).toBe(edge + 10 - IDLE_LEAD_MS * 10);
  });

  it("never jumps past the pages loaded so far", () => {
    // nothing loaded after the clock and more pages to come: wait
    expect(idleJump(T, null, 60, T + H, T + 3 * H)).toBeNull();
    // the next event is beyond the horizon: up to the horizon only
    expect(idleJump(T, T + 2 * H, 60, T + H, T + 3 * H)).toBe(T + H);
    // already at the horizon: nothing to do
    expect(idleJump(T + H, T + 2 * H, 60, T + H, T + 3 * H)).toBeNull();
  });

  it("goes straight to the end when nothing is left", () => {
    expect(idleJump(T, null, 60, T + 3 * H, T + 3 * H)).toBe(T + 3 * H);
    expect(idleJump(T + 3 * H - 1000, null, 60, T + 3 * H, T + 3 * H)).toBeNull(); // close
  });

  it("only moves forward: a late event never pulls the clock back", () => {
    expect(idleJump(T + H, T + H - 5000, 10, T + 3 * H, T + 3 * H)).toBeNull();
  });

  it("says how much real time was skipped", () => {
    expect(skipLabel(45_000)).toBe("salto di 45 s");
    expect(skipLabel(12 * 60_000)).toBe("salto di 12 min");
    expect(skipLabel(2 * H + 5 * 60_000)).toBe("salto di 2 h 05 min");
    expect(skipLabel(3 * H)).toBe("salto di 3 h");
  });
});
