/**
 * The TV screens' grids never let a column grow past the screen (Matteo 10/12: «ora sforano
 * a destra!»): a plain `1fr` column is at least as wide as its widest unbreakable line (a
 * long name, a row of numbers), so one long portfolio name pushed the right column off the
 * TV. Every fractional column is `minmax(0, …fr)` and every Panel is `min-w-0`; the long
 * text truncates inside. The full visual check (every screen, heavy data, 1920×1080 and
 * 1280×720, screenshots): `npm run check:tv-layout` (scripts/tv-overflow.mjs).
 */
import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

const DIR = path.resolve(__dirname);
const FILES = fs.readdirSync(DIR).filter((f) => f.endsWith(".tsx") && !f.endsWith(".test.tsx"));

describe("TV layout: columns never wider than the screen", () => {
  it.each(FILES)("%s: fractional grid columns are minmax(0, …fr)", (file) => {
    const src = fs.readFileSync(path.join(DIR, file), "utf8");
    const templates = [...src.matchAll(/grid-cols-\[([^\]]+)\]/g)].map((m) => m[1]);
    for (const t of templates) {
      for (const track of t.split("_")) {
        if (/fr\b/.test(track)) expect(track, `${file}: grid-cols-[${t}]`).toMatch(/^minmax\(0,[\d.]+fr\)$/);
      }
    }
  });

  it("the Panel box can shrink below its content's width", () => {
    const src = fs.readFileSync(path.join(DIR, "screens.tsx"), "utf8");
    const panel = src.slice(src.indexOf("export function Panel"), src.indexOf("export function Empty"));
    expect(panel).toMatch(/<section[^>]*min-w-0/);
  });
});
