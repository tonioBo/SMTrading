/** Chart series helpers of the line/area charts (`components/charts/EquityChart`, used by
 * the strategy research; `toSeriesData` also by the «Andamento» TotalTrendChart). */
import { cssColor, toSeconds, withAlpha, type Palette } from "@/lib/chartTheme";
import type { ChartLine, ChartPoint } from "@/lib/lineChart";

/** Series colours: distinct in light and dark mode. */
export const SERIES_COLORS = ["#10b981", "#3b82f6", "#a855f7", "#f59e0b", "#ec4899", "#06b6d4", "#84cc16", "#f97316"];

// ---------------------------------------------------------------- the chart's series

export interface SeriesPoint {
  time: number; // UTC seconds
  value: number;
}

export interface EquitySeries {
  key: string;
  /** area: a portfolio (gradient); line: the «Totale» (bold) or an index (thin); goal: a
   * hidden flat series carrying the goal's labelled price line (and the autoscale) */
  kind: "area" | "line" | "goal";
  color: string;
  lineWidth: 1 | 2 | 3;
  topColor?: string;
  bottomColor?: string;
  data: SeriesPoint[];
  priceLine?: { price: number; title: string; color: string };
}

/** Points as chart data: UTC seconds, ascending, one per second (the last wins). */
export function toSeriesData(points: ChartPoint[]): SeriesPoint[] {
  const byTime = new Map<number, number>();
  for (const p of points) if (Number.isFinite(p.t) && Number.isFinite(p.v)) byTime.set(toSeconds(p.t), p.v);
  return [...byTime.entries()].sort((a, b) => a[0] - b[0]).map(([time, value]) => ({ time, value }));
}

/**
 * The lines as chart series, drawn in this order: the portfolios (areas with a gradient:
 * stronger with one portfolio), the indices (thin), the «Totale» (bold, on top), then the
 * goals (labelled dashed price lines). Colours resolved for the canvas.
 */
export function equitySeries(lines: ChartLine[], palette: Palette, single: boolean): EquitySeries[] {
  const rank = (l: ChartLine) => (l.reference ? 3 : l.bold ? 2 : l.thin ? 1 : 0);
  return [...lines]
    .filter((l) => l.points.length > 0)
    .sort((a, b) => rank(a) - rank(b))
    .map((l) => {
      const color = cssColor(l.color, palette);
      const data = toSeriesData(l.points);
      return { l, color, data };
    })
    // no finite point left: nothing to draw (and no price line at a made-up 0)
    .filter(({ data }) => data.length > 0)
    .map(({ l, color, data }): EquitySeries => {
      if (l.reference) {
        return { key: l.key, kind: "goal", color, lineWidth: 1, data, priceLine: { price: data[0].value, title: l.tag ?? l.label, color } };
      }
      if (l.bold || l.thin) return { key: l.key, kind: "line", color, lineWidth: l.bold ? 3 : 1, data };
      return {
        key: l.key,
        kind: "area",
        color,
        lineWidth: 2,
        topColor: withAlpha(color, single ? 0.35 : 0.12),
        bottomColor: withAlpha(color, 0),
        data,
      };
    });
}

export interface TooltipRow {
  key: string;
  label: string;
  color: string;
  /** the value: euros where known (an index: its %) */
  value: string;
  /** the change since the range start: "+5,00 € · +2,00%" (null for an index) */
  change: string | null;
  bold?: boolean;
}
