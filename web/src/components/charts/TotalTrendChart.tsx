/**
 * The dashboard's «Andamento» (Lightweight Charts): one series, the «Totale» gain in €
 * since the range start, a baseline at 0 € (green area above, red below, the 0 always in
 * view), plus the goal's expected gain as a dashed line; a crosshair tooltip with the
 * date, the gain, the goal there and the gap. Lazily loaded (components/charts/index.tsx).
 */
import { BaselineSeries, LineSeries, LineStyle, type AutoscaleInfo, type ISeriesApi, type MouseEventParams, type SeriesType, type Time, type UTCTimestamp } from "lightweight-charts";
import { useEffect, useMemo, useRef, useState } from "react";
import { usePalette } from "@/components/charts/hooks";
import { customFormat, isChartAlive, removeSeriesSafely, useLwChart } from "@/components/charts/lwc";
import type { TotalTrendChartProps } from "@/components/charts/types";
import { withAlpha } from "@/lib/chartTheme";
import { toSeriesData } from "@/lib/equityHistory";
import { signedNumber, timeLabel } from "@/lib/lineChart";
import { useIsNarrow } from "@/lib/media";
import { trendTip } from "@/lib/totalTrend";

/** The axis: whole euros from 100 € on, cents below. */
const gainLabel = (v: number) => `${signedNumber(v, Math.abs(v) >= 100 ? 0 : 2)} €`;
const money = (v: number) => `${signedNumber(v, 2)} €`;

/** The autoscale keeps 0 € in view (the line the areas start from). */
function withZero(base: () => AutoscaleInfo | null): AutoscaleInfo | null {
  const r = base();
  if (!r || !r.priceRange) return r;
  return { ...r, priceRange: { minValue: Math.min(0, r.priceRange.minValue), maxValue: Math.max(0, r.priceRange.maxValue) } };
}

export default function TotalTrendChart({ gain, goal, daily, ariaLabel, resetKey, label = "Totale" }: TotalTrendChartProps) {
  const ref = useRef<HTMLDivElement>(null);
  const palette = usePalette();
  const height = useIsNarrow() ? 220 : 280;
  const chart = useLwChart(ref, { palette, daily, height });
  const [tip, setTip] = useState<{ t: number; x: number } | null>(null);
  const [failed, setFailed] = useState<unknown>(null);
  const data = useMemo(() => ({ gain: toSeriesData(gain), goal: toSeriesData(goal) }), [gain, goal]);
  const broken = failed === data;

  useEffect(() => {
    if (!chart) return;
    const created: ISeriesApi<SeriesType>[] = [];
    const priceFormat = customFormat(gainLabel, 0.01);
    try {
      const total = chart.addSeries(BaselineSeries, {
        baseValue: { type: "price", price: 0 },
        topLineColor: palette.gain,
        topFillColor1: withAlpha(palette.gain, 0.3),
        topFillColor2: withAlpha(palette.gain, 0.04),
        bottomLineColor: palette.loss,
        bottomFillColor1: withAlpha(palette.loss, 0.04),
        bottomFillColor2: withAlpha(palette.loss, 0.3),
        lineWidth: 2,
        priceFormat,
        priceLineVisible: false,
        lastValueVisible: true,
        autoscaleInfoProvider: withZero,
      });
      created.push(total);
      total.setData(data.gain.map((p) => ({ time: p.time as UTCTimestamp, value: p.value })));
      total.createPriceLine({ price: 0, color: palette.muted, lineWidth: 1, lineStyle: LineStyle.Solid, axisLabelVisible: false, title: "" });
      if (data.goal.length > 0) {
        const line = chart.addSeries(LineSeries, {
          color: palette.warn,
          lineWidth: 2,
          lineStyle: LineStyle.Dashed,
          priceFormat,
          priceLineVisible: false,
          lastValueVisible: true,
          crosshairMarkerVisible: false,
          title: "obiettivo",
        });
        created.push(line);
        line.setData(data.goal.map((p) => ({ time: p.time as UTCTimestamp, value: p.value })));
      }
    } catch (e) {
      // data the library refuses: this chart says so, the page goes on
      console.error("Andamento: grafico non disponibile", e);
      removeSeriesSafely(chart, created);
      setFailed(data);
      return;
    }
    chart.timeScale().fitContent();
    return () => {
      if (!isChartAlive(chart)) return;
      removeSeriesSafely(chart, created);
    };
  }, [chart, data, palette, resetKey]);

  useEffect(() => {
    if (!chart) return;
    const onMove = (param: MouseEventParams<Time>) => {
      if (param.time == null || !param.point || param.point.x < 0) setTip(null);
      else setTip({ t: Number(param.time) * 1000, x: param.point.x });
    };
    chart.subscribeCrosshairMove(onMove);
    return () => {
      if (isChartAlive(chart)) chart.unsubscribeCrosshairMove(onMove);
    };
  }, [chart]);

  const row = tip && !broken ? trendTip(gain, goal, tip.t) : null;
  const width = ref.current?.clientWidth ?? 0;
  const right = tip != null && width > 0 && tip.x > width / 2;
  return (
    <div className="relative w-full select-none" role="img" aria-label={ariaLabel} data-testid="total-trend-chart">
      <div ref={ref} className={broken ? "invisible w-full" : "w-full"} style={{ height }} />
      {broken && (
        <p className="absolute inset-0 flex items-center justify-center text-sm text-muted" role="status">
          Grafico non disponibile
        </p>
      )}
      {tip && row && (
        <div
          role="tooltip"
          className="pointer-events-none absolute top-1 z-10 min-w-40 max-w-[85%] rounded-md border border-border bg-bg/95 p-2 text-xs text-fg shadow-md"
          style={right ? { right: width - tip.x + 12 } : { left: tip.x + 12 }}
        >
          <p className="num mb-1 text-muted">{timeLabel(tip.t, daily ? "day" : "full")}</p>
          <dl className="num grid grid-cols-[auto_auto] gap-x-3 gap-y-0.5">
            <dt>{label}</dt>
            <dd className={`text-right font-semibold ${row.total < 0 ? "text-loss" : "text-gain"}`}>{money(row.total)}</dd>
            {row.goal != null && (
              <>
                <dt className="text-muted">Obiettivo</dt>
                <dd className="text-right">{money(row.goal)}</dd>
                <dt className="text-muted">Scarto</dt>
                <dd className={`text-right ${row.gap! < 0 ? "text-loss" : "text-gain"}`}>{money(row.gap!)}</dd>
              </>
            )}
          </dl>
        </div>
      )}
    </div>
  );
}
