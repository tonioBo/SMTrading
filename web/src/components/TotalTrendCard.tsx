import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import {
  EQUITY_HISTORY_RANGES,
  HOURLY_RANGES,
  TOTAL_TREND_RANGES,
  useEquityHistory,
  type EquityHistory,
  type EquityHistoryRange,
} from "@/api/hooks/equityHistory";
import { TotalTrendChart } from "@/components/charts";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { chartNumber, signedNumber, timeLabel } from "@/lib/lineChart";
import {
  countedPortfolios,
  focusGoal,
  gainPoints,
  goalTrajectory,
  headline,
  netPortfolios,
  ranking,
  realPortfolios,
  totalGainPoints,
  valuedFlows,
  type GoalPace,
  type RankRow,
} from "@/lib/totalTrend";

const CHANGE_HINT = "include depositi e prelievi (cambio non disponibile)";
const REAL_HINT = "depositi e prelievi esclusi: non sono guadagni";

const RealMark = () => (
  <span className="ml-1 whitespace-nowrap text-xs font-semibold text-loss">
    🔴 REALE
  </span>
);

/** No portfolio counted in the totals but real-money ones (owner 09/12: only the real
 * accounts): the card is theirs, «Conti reali». */
const realOnly = (data: EquityHistory) =>
  countedPortfolios(data).length === 0 && realPortfolios(data).length > 0;

/** The card offers «Obiettivo» only with a focus goal over counted portfolios. */
const goalOffered = (data: EquityHistory) =>
  focusGoal(data) != null && !realOnly(data);

function trendView(data: EquityHistory, range: EquityHistoryRange) {
  const real = realPortfolios(data);
  if (realOnly(data)) {
    const net = netPortfolios(real);
    const head = headline(data, range, { portfolios: net });
    return {
      realOnly: true,
      net: true,
      gain: gainPoints(real, { net: true }),
      goal: [],
      head: head && { ...head, goal: null },
      rank: { rows: [], axis: 0 },
      real: ranking(data, net),
    };
  }
  // owner 11/12: the «Totale» is net of deposits and withdrawals too, as the goals
  const gain = totalGainPoints(data);
  return {
    realOnly: false,
    net: valuedFlows(countedPortfolios(data)),
    gain,
    goal: goalTrajectory(data, focusGoal(data), gain),
    head: headline(data, range),
    rank: ranking(data),
    real: ranking(data, netPortfolios(real)),
  };
}

const eur = (v: number) => `${signedNumber(v, 2)} €`;
const pct = (v: number) => `${signedNumber(v, 2)}%`;
const tone = (v: number) =>
  Number(v.toFixed(2)) < 0 ? "text-loss" : "text-gain";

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
        <span
          className={`num font-semibold ${ahead ? "text-gain" : "text-loss"}`}
        >
          {ahead ? "AVANTI" : "INDIETRO"} di{" "}
          {chartNumber(Math.abs(g.gap_eur), 2)} €
        </span>
      </p>
      <p className="text-xs text-muted">
        {g.name}: {pct(g.target_pct)} entro il {timeLabel(g.end, "day")}; la
        linea tratteggiata è dove dovremmo essere, giorno per giorno
      </p>
    </div>
  );
}

/** One ranking: a row per portfolio (linked), its bar on the list's own scale around 0 €. */
function RankList({
  rank,
  label,
  rowTestId,
}: {
  rank: { rows: RankRow[]; axis: number };
  label: string;
  rowTestId: string;
}) {
  return (
    <ol className="space-y-1.5" aria-label={label}>
      {rank.rows.map((r) => (
        <li
          key={r.id}
          className="grid grid-cols-[minmax(0,8rem)_minmax(0,1fr)_auto] items-center gap-2 text-sm sm:grid-cols-[minmax(0,12rem)_minmax(0,1fr)_auto]"
          data-testid={rowTestId}
        >
          <Link
            to={`/portafogli/${r.id}`}
            className="truncate hover:underline"
            title={r.name}
          >
            {r.name}
          </Link>
          <span
            className="relative h-3 rounded-sm bg-border/40"
            aria-hidden="true"
          >
            {rank.axis > 0 && (
              <span
                className="absolute inset-y-[-2px] w-px bg-muted"
                style={{ left: `${rank.axis}%` }}
              />
            )}
            <span
              className={`absolute inset-y-0 rounded-sm ${r.change_eur < 0 ? "bg-loss" : "bg-gain"}`}
              style={{
                left: `${r.left}%`,
                width: `${Math.max(r.width, r.change_eur === 0 ? 0 : 0.5)}%`,
              }}
              data-testid="trend-rank-bar"
            />
          </span>
          <span className="num whitespace-nowrap text-right">
            <span className={`font-medium ${tone(r.change_eur)}`}>
              {eur(r.change_eur)}
            </span>
            {r.change_pct != null && (
              <span className="ml-1.5 text-xs text-muted">
                {pct(r.change_pct)}
              </span>
            )}
          </span>
        </li>
      ))}
    </ol>
  );
}

const GOAL_KEY = "smt.andamento.obiettivo";

/** Whether the last answer offered the goal (true when unknown: the goal's period first). */
function rememberedGoal(): boolean {
  try {
    return localStorage.getItem(GOAL_KEY) !== "0";
  } catch {
    return true;
  }
}

function rememberGoal(on: boolean) {
  try {
    localStorage.setItem(GOAL_KEY, on ? "1" : "0");
  } catch {
    // private mode: asked twice, as before
  }
}

/**
 * Owner 09/12, only the real accounts: with no portfolio counted in the totals but
 * real-money ones (the dashboard now lists only those), the card is «Conti reali»: their
 * summed gain in € net of deposits and withdrawals (% on their summed first points), its
 * chart, and their bars marked REALE. Without a focus goal «Obiettivo» is not offered and
 * the range is the last 3 months (owner 13/12; before: 30 days).
 *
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
  // the last answer's: the buttons stay put while another range loads. Revisione 15/12
  // (1·I8): remembered between openings, so with only real accounts (no goal offered) the
  // Plancia asks «3m» at once instead of «goal» and then «3m»
  const [withGoal, setWithGoalState] = useState(rememberedGoal);
  const setWithGoal = (on: boolean) => {
    setWithGoalState(on);
    rememberGoal(on);
  };
  const active = range === "goal" && !withGoal ? "3m" : range;
  const { data, isLoading, isError } = useEquityHistory(active, undefined, { keepPrevious: true });
  if (data && goalOffered(data) !== withGoal) setWithGoal(goalOffered(data));
  const ranges = withGoal ? TOTAL_TREND_RANGES : EQUITY_HISTORY_RANGES;
  // the answer's own range: the previous one while the next loads
  const shown = data?.range ?? active;
  const view = useMemo(
    () => (data ? trendView(data, shown) : null),
    [data, shown],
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
                <span className="font-medium">
                  {view.realOnly ? "Conti reali" : "Totale"}:{" "}
                </span>
                <span
                  className={`num font-semibold ${tone(view.head.gain_eur)}`}
                >
                  {eur(view.head.gain_eur)}
                  {view.head.gain_pct != null &&
                    ` (${pct(view.head.gain_pct)})`}
                </span>
                <span className="text-sm text-muted"> {view.head.since}</span>
                {view.realOnly && <RealMark />}
              </p>
              {view.head.goal && <GoalLine g={view.head.goal} />}
            </div>
            <TotalTrendChart
              gain={view.gain}
              goal={view.goal}
              daily={!HOURLY_RANGES.has(active)}
              resetKey={active}
              label={view.realOnly ? "Conti reali" : undefined}
              ariaLabel={`Guadagno ${view.realOnly ? "dei conti reali" : "del totale"} in euro ${view.head.since}${view.goal.length > 0 ? ", con la linea dell'obiettivo" : ""}`}
            />
            {!view.realOnly && (
              <section aria-labelledby="trend-ranking">
                <h3 id="trend-ranking" className="mb-2 text-sm font-medium">
                  Portafogli{" "}
                  <span className="font-normal text-muted">
                    ({view.head.since})
                  </span>
                </h3>
                <RankList
                  rank={view.rank}
                  label="Classifica dei portafogli"
                  rowTestId="trend-rank-row"
                />
              </section>
            )}
            {view.real.rows.length > 0 && (
              <section
                aria-labelledby="trend-real-title"
                data-testid="trend-real"
              >
                <h3 id="trend-real-title" className="mb-2 text-sm font-medium">
                  Conti reali <RealMark />{" "}
                  <span className="font-normal text-muted">
                    ({view.head.since}; denaro vero
                    {view.realOnly ? "" : ", non sommati nel totale"})
                  </span>
                </h3>
                <RankList
                  rank={view.real}
                  label="Conti reali"
                  rowTestId="trend-real-row"
                />
              </section>
            )}
            <p className="text-xs text-muted">
              {view.net ? REAL_HINT : CHANGE_HINT}
            </p>
          </>
        )}
      </CardContent>
    </Card>
  );
}
