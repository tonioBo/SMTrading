import { Link } from "react-router-dom";
import { useOpenPositions } from "@/api/hooks/positions";
import type { Dashboard, GoalProgress } from "@/api/types";
import { GoalBar } from "@/components/GoalBar";
import { Money } from "@/components/Money";
import { Pct } from "@/components/Pct";
import { Pnl } from "@/components/Pnl";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { formatClock, formatSignedMoney } from "@/lib/format";
import { goalTargetLabel } from "@/lib/goals";
import { accountGoal, totalGoal } from "@/lib/plancia";
import { cn } from "@/lib/utils";

/** «Obiettivo, al netto dei versamenti»: the goal's target, its result net of deposits, the bar. */
function AccountGoal({ g }: { g: GoalProgress }) {
  return (
    <div className="space-y-1">
      <div className="flex flex-wrap justify-between gap-2 text-xs text-muted">
        <span>
          {`Obiettivo «${g.name}» ${goalTargetLabel(g.kind, g.target_pct)}, al netto dei versamenti`}
          {g.change_eur != null && `: ${formatSignedMoney(g.change_eur, "EUR")}`}
        </span>
        {g.pct != null && <Pct value={g.pct} tone />}
      </div>
      <GoalBar pct={g.pct} target={g.target_pct} kind={g.kind} elapsed={g.elapsed_pct} label={`Obiettivo ${g.name}`} />
    </div>
  );
}

/** «Conti reali» (owner 09/12: the real accounts only, the simulated ones apart): the total, each account with its
 * titles and its goal net of deposits. `moodAlerts`: titles with a social-mood alert today. */
export function RealAccountsCard({
  data,
  goals,
  moodAlerts,
  failed = false,
  updatedAt,
}: {
  data: Dashboard | undefined;
  goals: GoalProgress[] | undefined;
  moodAlerts: Set<string>;
  /** the last /api/dashboard read failed (revisione 15/12: it said «Caricamento…» for ever) */
  failed?: boolean;
  /** when `data` was read (ms): said when the newest read failed and `data` is older */
  updatedAt?: number;
}) {
  const positions = useOpenPositions().data?.positions ?? [];
  const accounts = data?.real_money ?? [];
  const total = totalGoal(goals);
  return (
    <Card className="flex min-w-0 flex-col">
      <CardHeader className="flex flex-row flex-wrap items-baseline justify-between gap-2 space-y-0 pb-3">
        <CardTitle>Conti reali</CardTitle>
        <span className="text-xs text-muted">soldi veri, separati dai simulati</span>
      </CardHeader>
      <CardContent className="flex flex-1 flex-col gap-4">
        {failed && data && updatedAt ? (
          <p className="text-xs text-warn" role="status">
            {`Aggiornamento non riuscito: dati delle ${formatClock(new Date(updatedAt).toISOString())}, riprovo tra poco`}
          </p>
        ) : null}
        {!data ? (
          failed ? (
            <p className="text-sm text-loss" role="status">Conti non disponibili: riprovo tra poco</p>
          ) : (
            <p className="text-sm text-muted">Caricamento…</p>
          )
        ) : accounts.length === 0 ? (
          <p className="text-sm text-muted">Nessun conto reale collegato</p>
        ) : (
          <>
            <div className="flex flex-col gap-0.5">
              <span className="text-xs text-muted">Totale</span>
              <Money value={data.real_equity_eur ?? null} className="text-3xl font-semibold tracking-tight" />
              <span className="text-sm text-muted">
                {"Oggi: "}
                <Pnl value={data.real_day_pnl_eur ?? null} pct={data.real_day_pnl_pct ?? null} />
              </span>
              {total && total.change_eur != null && (
                <span className="text-sm text-muted" data-testid="real-net-result">
                  {`Risultato al netto dei versamenti (${total.name}): `}
                  <strong className={cn("num", Number(total.change_eur) < 0 ? "text-loss" : "text-gain")}>
                    {formatSignedMoney(total.change_eur, "EUR")}
                  </strong>
                </span>
              )}
            </div>
            <ul aria-label="Conti reali" className="flex flex-col gap-3">
              {accounts.map((a) => {
                const p = data.portfolios.find((x) => x.id === a.id);
                const symbols = [...new Set(positions.filter((x) => x.portfolio_id === a.id).map((x) => x.symbol))];
                const goal = accountGoal(goals, a.id);
                return (
                  <li key={a.id} className="flex flex-col gap-2 rounded-md border border-border bg-bg p-3">
                    <div className="flex flex-wrap items-baseline justify-between gap-2">
                      <Link to={`/portafogli/${a.id}`} className="font-semibold hover:underline">{a.name}</Link>
                      <Money value={a.equity_eur} className="text-lg font-semibold" />
                    </div>
                    <span className="text-xs text-muted">
                      {[p?.mode_label, `${symbols.length} ${symbols.length === 1 ? "titolo" : "titoli"} in posizione`].filter(Boolean).join(" · ")}
                      {p?.day_pnl_eur != null && (
                        <>
                          {" · oggi "}
                          <Pnl value={p.day_pnl_eur} pct={p.day_pnl_pct} />
                        </>
                      )}
                    </span>
                    {symbols.length > 0 && (
                      <ul aria-label={`Titoli di ${a.name}`} className="flex flex-wrap gap-1.5">
                        {symbols.map((s) => (
                          <li
                            key={s}
                            className={cn("num rounded px-2 py-0.5 text-xs", moodAlerts.has(s) ? "bg-warn/15 text-warn" : "bg-border")}
                          >
                            {moodAlerts.has(s) ? `${s} · avviso` : s}
                          </li>
                        ))}
                      </ul>
                    )}
                    {goal && <AccountGoal g={goal} />}
                  </li>
                );
              })}
            </ul>
          </>
        )}
        <div className="mt-auto flex flex-wrap justify-between gap-2 border-t border-border pt-3 text-sm">
          <span className="text-muted">I conti simulati restano a parte, nelle loro pagine</span>
          <Link to="/portafogli" className="text-accent hover:underline">Apri i portafogli</Link>
        </div>
      </CardContent>
    </Card>
  );
}
