import { useMemo, useState } from "react";
import {
  EQUITY_HISTORY_RANGES,
  HOURLY_RANGES,
  TOTAL_TREND_RANGES,
  useEquityHistory,
  type EquityHistoryRange,
} from "@/api/hooks/equityHistory";
import { TotalTrendChart } from "@/components/charts";
import { GoalLine } from "@/components/TotalTrendCard";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { signedNumber } from "@/lib/lineChart";
import { portfolioTrend, type PortfolioTrend } from "@/lib/totalTrend";

const CHANGE_HINT = "include depositi e prelievi (cambio non disponibile)";
const NET_HINT = "al netto di depositi e prelievi";
const FLOWS_LABEL: Record<
  NonNullable<PortfolioTrend["flows"]>["kind"],
  string
> = {
  deposit: "depositi",
  withdrawal: "prelievi",
  both: "depositi e prelievi",
};

const eur = (v: number) => `${signedNumber(v, 2)} €`;
const pct = (v: number) => `${signedNumber(v, 2)}%`;
const tone = (v: number) =>
  Number(v.toFixed(2)) < 0 ? "text-loss" : "text-gain";

/**
 * The portfolio page's «Andamento», in the dashboard's language (TotalTrendCard) for one
 * portfolio:
 * - Headline: «Portafoglio: +X € (+Y%)» since the range start, net of deposits and
 *   withdrawals (as the dashboard's «Conti reali» and, owner 11/12, the goals), with the
 *   period's flows on a line of their own (lib/totalTrend portfolioTrend) and, when the portfolio has
 *   its own active «at least» goal running today (the server's `focus_goal_id` with
 *   `portfolio_id`), where that goal says it should be today and the gap in €.
 * - Chart: the portfolio's gain in € (green above 0, red below), that goal's pace dashed.
 * The default range is the goal's period («Obiettivo»); without an own goal the button is
 * not offered and the range is the last 30 days (the server answers `goal` with `1m`). A
 * portfolio counted only in the total goal, or out of the totals (real account, games),
 * has no goal line here: the total goal is the dashboard's.
 */
export function PortfolioTrendCard({ portfolioId }: { portfolioId: string }) {
  const [range, setRange] = useState<EquityHistoryRange>("goal");
  const { data, isLoading, isError } = useEquityHistory(range, portfolioId);
  // the last answer's: the buttons stay put while another range loads
  const [ownGoal, setOwnGoal] = useState(true);
  if (data && (data.focus_goal_id != null) !== ownGoal)
    setOwnGoal(data.focus_goal_id != null);
  const ranges = ownGoal ? TOTAL_TREND_RANGES : EQUITY_HISTORY_RANGES;
  const active = range === "goal" && !ownGoal ? "1m" : range;
  const view = useMemo(
    () => (data ? portfolioTrend(data, range, portfolioId) : null),
    [data, range, portfolioId],
  );

  return (
    <Card>
      <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2 space-y-0">
        <CardTitle>Andamento</CardTitle>
        <div className="flex flex-wrap gap-1" role="group" aria-label="Periodo">
          {ranges.map((r) => (
            <Button
              key={r.value}
              size="sm"
              variant={r.value === active ? "secondary" : "ghost"}
              aria-pressed={r.value === active}
              onClick={() => setRange(r.value)}
            >
              {r.label}
            </Button>
          ))}
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        {isError ? (
          <p className="py-16 text-center text-sm text-loss">
            Impossibile caricare l&apos;andamento
          </p>
        ) : isLoading || !view ? (
          <p className="py-16 text-center text-sm text-muted">Caricamento…</p>
        ) : !view.head || view.gain.length === 0 ? (
          <p className="py-16 text-center text-sm text-muted">
            Nessun dato nel periodo
          </p>
        ) : (
          <>
            <div className="space-y-1">
              <p className="text-base sm:text-lg" data-testid="trend-headline">
                <span className="font-medium">Portafoglio: </span>
                <span
                  className={`num font-semibold ${tone(view.head.gain_eur)}`}
                >
                  {eur(view.head.gain_eur)}
                  {view.head.gain_pct != null &&
                    ` (${pct(view.head.gain_pct)})`}
                </span>
                <span className="text-sm text-muted"> {view.head.since}</span>
              </p>
              {view.flows && (
                <p className="text-sm text-muted" data-testid="trend-flows">
                  {FLOWS_LABEL[view.flows.kind]} nel periodo:{" "}
                  <span className="num">{eur(view.flows.eur)}</span>
                </p>
              )}
              {view.head.goal && <GoalLine g={view.head.goal} />}
            </div>
            <TotalTrendChart
              gain={view.gain}
              goal={view.goal}
              daily={!HOURLY_RANGES.has(active)}
              resetKey={active}
              label="Portafoglio"
              ariaLabel={`Guadagno del portafoglio in euro ${view.head.since}${view.goal.length > 0 ? ", con la linea dell'obiettivo" : ""}`}
            />
            <p className="text-xs text-muted">
              {view.net ? NET_HINT : CHANGE_HINT}
            </p>
          </>
        )}
      </CardContent>
    </Card>
  );
}
