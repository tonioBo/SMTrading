import { describe, expect, it } from "vitest";
import { blurStep, type Sprite, SpriteCache } from "./sprites";

const sprite = (n: number): Sprite => ({ cv: { width: n } as HTMLCanvasElement, x: 0, y: 0, w: n, h: n });

describe("sprite cache", () => {
  it("draws a sprite once and hands it back after", () => {
    const c = new SpriteCache(4);
    let made = 0;
    const make = () => sprite(++made);
    const a = c.get("a", make);
    expect(c.get("a", make)).toBe(a);
    expect(made).toBe(1);
    expect(c.made).toBe(1);
  });

  it("drops the least recently used beyond its size", () => {
    const c = new SpriteCache(2);
    c.get("a", () => sprite(1));
    c.get("b", () => sprite(2));
    c.get("a", () => sprite(9)); // a used again: b is the oldest
    c.get("c", () => sprite(3));
    expect(c.size).toBe(2);
    expect(c.get("a", () => sprite(9))?.w).toBe(1);
    expect(c.get("b", () => sprite(4))?.w).toBe(4); // drawn again
  });

  it("forgets everything on clear (a new pixel density, new fonts)", () => {
    const c = new SpriteCache(4);
    c.get("a", () => sprite(1));
    c.clear();
    expect(c.size).toBe(0);
    expect(c.get("a", () => sprite(2))?.w).toBe(2);
  });

  it("keeps a sprite that could not be drawn as none, without trying again", () => {
    const c = new SpriteCache(4);
    let tries = 0;
    c.get("x", () => (tries++, null));
    expect(c.get("x", () => (tries++, null))).toBeNull();
    expect(tries).toBe(1);
  });

  it("rounds a halo's blur to steps no eye tells apart", () => {
    expect(blurStep(4.4)).toBe(4);
    expect(blurStep(18.6)).toBe(19);
    expect(blurStep(31)).toBe(32);
    expect(blurStep(47.9)).toBe(48);
    // a fading heat (48 → 18 px) needs at most 20 halos
    const steps = new Set(Array.from({ length: 300 }, (_, i) => blurStep(18 + (30 * i) / 299)));
    expect(steps.size).toBeLessThanOrEqual(20);
  });
});
