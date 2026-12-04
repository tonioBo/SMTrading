/**
 * The dashboard's «Andamento» chart on the real Lightweight Charts (not the stand-in of
 * src/test): the baseline series with its 0 € line and autoscale, the dashed goal line,
 * a change of data — without the library refusing anything.
 */
import { render, screen } from "@testing-library/react";
import { afterAll, beforeAll, expect, it, vi } from "vitest";
import TotalTrendChart from "@/components/charts/TotalTrendChart";

vi.unmock("lightweight-charts");

function noopContext(): CanvasRenderingContext2D {
  const known: Record<string, unknown> = {
    measureText: (t: string) => ({ width: t.length * 6, actualBoundingBoxAscent: 8, actualBoundingBoxDescent: 2 }),
    getImageData: () => ({ data: new Uint8ClampedArray(4) }),
    createLinearGradient: () => ({ addColorStop: () => {} }),
    getLineDash: () => [],
  };
  return new Proxy(known, {
    get: (t, k) => (typeof k === "string" && k in t ? t[k] : () => {}),
    set: (t, k, v) => {
      if (typeof k === "string") t[k] = v;
      return true;
    },
  }) as unknown as CanvasRenderingContext2D;
}

const restore: (() => void)[] = [];
beforeAll(() => {
  const getContext = HTMLCanvasElement.prototype.getContext;
  HTMLCanvasElement.prototype.getContext = noopContext as unknown as typeof getContext;
  const matchMedia = window.matchMedia;
  window.matchMedia = ((query: string) => ({ matches: false, media: query, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} })) as unknown as typeof matchMedia;
  restore.push(() => (HTMLCanvasElement.prototype.getContext = getContext), () => (window.matchMedia = matchMedia));
});
afterAll(() => restore.forEach((r) => r()));

const day = (d: number) => Date.UTC(2026, 10, d, 23);

it("draws gain and goal, then new data, on the real library", async () => {
  const errors = vi.spyOn(console, "error").mockImplementation(() => {});
  const gain = [1, 2, 3, 4].map((d, i) => ({ t: day(22 + d), v: [0, -40.5, 12.25, 71][i] }));
  const goal = [0, 1, 2, 3, 4].map((d) => ({ t: day(22 + d), v: d * 20 }));
  const { rerender } = render(<TotalTrendChart gain={gain} goal={goal} daily ariaLabel="Andamento" resetKey="goal" />);
  expect(await screen.findByTestId("total-trend-chart")).toBeInTheDocument();
  rerender(<TotalTrendChart gain={gain.slice(1)} goal={[]} daily={false} ariaLabel="Andamento" resetKey="1w" />);
  expect(screen.queryByText("Grafico non disponibile")).toBeNull();
  expect(errors).not.toHaveBeenCalled();
  errors.mockRestore();
});
