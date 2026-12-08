import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { HOURLY_RANGES, TOTAL_TREND_RANGES, useEquityHistory, type EquityHistoryRange } from "@/api/hooks/equityHistory";
import { TotalTrendChart } from "@/components/charts";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { chartNumber, signedNumber, timeLabel } from "@/lib/lineChart";
import { focusGoal, goalTrajectory, headline, ranking, realPortfolios, totalGainPoints, type GoalPace, type RankRow } from "@/lib/totalTrend";

const CHANGE_HINT = "include depositi e prelievi, come gli obiettivi";

const eur = (v: number) => `${signedNumber(v, 2)} €`;
const pct = (v: number) => `${signedNumber(v, 2)}%`;
const tone = (v: number) => (Number(v.toFixed(2)) < 0 ? "text-loss" : "text-gain");

/** «Obiettivo oggi: +0,60% (+180,00 €) → avanti di 27,00 €» and what it is measured on. */
export function GoalLine({ g }: { g: GoalPace }) {
  const ahead = g.gap_eur >= 0;
  return (
    <div data-testid="trend-goal">
      <p className="text-sm">
        <span className="text-muted">Obiettivo oggi: </span>
        <span className="num font-medium">
          {pct(g.expected_pct)} ({eur(g.expected_eur)})
        </span>
        <span className="text-muted"> → </span>
        <span className={`num font-semibold ${ahead ? "text-gain" : "text-loss"}`}>
          {ahead ? "AVANTI" : "INDIETRO"} di {chartNumber(Math.abs(g.gap_eur), 2)} €
        </span>
      </p>
      <p className="text-xs text-muted">
        {g.name}: {pct(g.target_pct)} entro il {timeLabel(g.end, "day")}; la linea tratteggiata è dove dovremmo essere, giorno per giorno
      </p>
    </div>
  );
}

/** One ranking: a row per portfolio (linked), its bar on the list's own scale around 0 €. */
function RankList({ rank, label, rowTestId }: { rank: { rows: RankRow[]; axis: number }; label: string; rowTestId: string }) {
  return (
    <ol className="space-y-1.5" aria-label={label}>
      {rank.rows.map((r) => (
        <li key={r.id} className="grid grid-cols-[minmax(0,8rem)_minmax(0,1fr)_auto] items-center gap-2 text-sm sm:grid-cols-[minmax(0,12rem)_minmax(0,1fr)_auto]" data-testid={rowTestId}>
          <Link to={`/portafogli/${r.id}`} className="truncate hover:underline" title={r.name}>
            {r.name}
          </Link>
          <span className="relative h-3 rounded-sm bg-border/40" aria-hidden="true">
            {rank.axis > 0 && <span className="absolute inset-y-[-2px] w-px bg-muted" style={{ left: `${rank.axis}%` }} />}
            <span
              className={`absolute inset-y-0 rounded-sm ${r.change_eur < 0 ? "bg-loss" : "bg-gain"}`}
              style={{ left: `${r.left}%`, width: `${Math.max(r.width, r.change_eur === 0 ? 0 : 0.5)}%` }}
              data-testid="trend-rank-bar"
            />
          </span>
          <span className="num whitespace-nowrap text-right">
            <span className={`font-medium ${tone(r.change_eur)}`}>{eur(r.change_eur)}</span>
            {r.change_pct != null && <span className="ml-1.5 text-xs text-muted">{pct(r.change_pct)}</span>}
          </span>
        </li>
      ))}
    </ol>
  );
}

/**
 * The dashboard's «Andamento»: at a glance how much the portfolios counted in the totals
 * gained (€ and %), whether that is on the goal's pace, and which portfolio does better.
 * - Headline: the «Totale» gain over the range (default `goal`: the focus goal's period,
 *   the same figure as the Goals page) and, with an active total «at least» goal, where it
 *   says we should be today and the gap in € (lib/totalTrend.ts).
 * - Chart: that gain in € over time, green above 0 and red below, with the goal's expected
 *   gain dashed (where the range overlaps its period).
 * - «Portafogli»: each counted portfolio's gain over the range, best first, as bars on one
 *   scale around 0 €, each linking to its page.
 * - «Conti reali» (owner 08/12): the real-money portfolios the same way, on their own
 *   scale, marked REALE and never summed in the «Totale» (only when there are any).
 * The portfolio detail has the same language for one portfolio (PortfolioTrendCard).
 */
export function TotalTrendCard() {
  const [range, setRange] = useState<EquityHistoryRange>("goal");
  const { data, isLoading, isError } = useEquityHistory(range);
  const view = useMemo(() => {
    if (!data) return null;
    const gain = totalGainPoints(data);
    return { gain, goal: goalTrajectory(data, focusGoal(data), gain), head: headline(data, range), rank: ranking(data), real: ranking(data, realPortfolios(data)) };
  }, [data, range]);

  return (
    <Card>
      <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2 space-y-0">
        <CardTitle>Andamento</CardTitle>
        <div className="flex flex-wrap gap-1" role="group" aria-label="Periodo">
          {TOTAL_TREND_RANGES.map((r) => (
            <Button key={r.value} size="sm" variant={r.value === range ? "secondary" : "ghost"} aria-pressed={r.value === range} onClick={() => setRange(r.value)}>
              {r.label}
            </Button>
          ))}
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        {isError ? (
          <p className="py-16 text-center text-sm text-loss">Impossibile caricare l&apos;andamento</p>
        ) : isLoading || !view ? (
          <p className="py-16 text-center text-sm text-muted">Caricamento…</p>
        ) : !view.head || view.gain.length === 0 ? (
          <p className="py-16 text-center text-sm text-muted">Nessun dato nel periodo</p>
        ) : (
          <>
            <div className="space-y-1">
              <p className="text-base sm:text-lg" data-testid="trend-headline">
                <span className="font-medium">Totale: </span>
                <span className={`num font-semibold ${tone(view.head.gain_eur)}`}>
                  {eur(view.head.gain_eur)}
                  {view.head.gain_pct != null && ` (${pct(view.head.gain_pct)})`}
                </span>
                <span className="text-sm text-muted"> {view.head.since}</span>
              </p>
              {view.head.goal && <GoalLine g={view.head.goal} />}
            </div>
            <TotalTrendChart
              gain={view.gain}
              goal={view.goal}
              daily={!HOURLY_RANGES.has(range)}
              resetKey={range}
              ariaLabel={`Guadagno del totale in euro ${view.head.since}${view.goal.length > 0 ? ", con la linea dell'obiettivo" : ""}`}
            />
            <section aria-labelledby="trend-ranking">
              <h3 id="trend-ranking" className="mb-2 text-sm font-medium">
                Portafogli <span className="font-normal text-muted">({view.head.since})</span>
              </h3>
              <RankList rank={view.rank} label="Classifica dei portafogli" rowTestId="trend-rank-row" />
            </section>
            {view.real.rows.length > 0 && (
              <section aria-labelledby="trend-real-title" data-testid="trend-real">
                <h3 id="trend-real-title" className="mb-2 text-sm font-medium">
                  Conti reali <span className="ml-1 whitespace-nowrap text-xs font-semibold text-loss">🔴 REALE</span>{" "}
                  <span className="font-normal text-muted">
                    ({view.head.since}; denaro vero, non sommati nel totale)
                  </span>
                </h3>
                <RankList rank={view.real} label="Conti reali" rowTestId="trend-real-row" />
              </section>
            )}
            <p className="text-xs text-muted">{CHANGE_HINT}</p>
          </>
        )}
      </CardContent>
    </Card>
  );
}
