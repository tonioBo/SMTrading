import { RejectReason } from "@/components/RejectReason";
import { Link } from "react-router-dom";
import { RECENT_EXECUTIONS_LIMIT, useRecentExecutions } from "@/api/hooks/dashboard";
import type { RecentExecution } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { formatDateTime, formatMoney, formatPct, formatQty, formatSignedMoney } from "@/lib/format";
import { cn } from "@/lib/utils";

export const NOT_COMPUTABLE = "risultato non calcolabile";

const RealMark = () => <span className="whitespace-nowrap text-xs font-semibold text-loss">🔴 REALE</span>;

/** The realized result of a sell (or a short cover): € (the instrument currency without
 * a rate) and %, green ▲ «guadagno» / red ▼ «perdita»; «—» when the cost basis is unknown. */
function Result({ e }: { e: RecentExecution }) {
  if (e.realized_pnl == null || e.realized_pnl_pct == null) {
    return (
      <span className="num text-muted" title={NOT_COMPUTABLE} aria-label={NOT_COMPUTABLE} data-testid="result">
        —
      </span>
    );
  }
  const amount = e.realized_pnl_eur ?? e.realized_pnl;
  const ccy = e.realized_pnl_eur != null ? "EUR" : e.currency;
  const n = Number(e.realized_pnl);
  const kind = n > 0 ? "gain" : n < 0 ? "loss" : "even";
  const word = kind === "gain" ? "guadagno" : kind === "loss" ? "perdita" : "pari";
  const icon = kind === "gain" ? "▲" : kind === "loss" ? "▼" : "=";
  return (
    <span
      className={cn("num whitespace-nowrap font-medium", kind === "gain" ? "text-gain" : kind === "loss" ? "text-loss" : "text-muted")}
      data-testid="result"
      data-result={kind}
    >
      <span aria-hidden="true">{icon}</span> {word} {formatSignedMoney(amount, ccy)} ({formatPct(e.realized_pnl_pct)})
    </span>
  );
}

/** Buy or sell at a glance (Matteo 10/12: «serve più chiarezza se sono acquisti o
 * vendite»): a coloured pill, blue for a buy and amber for a sell (not green/red, which
 * stay for gain and loss), with an arrow and the word. */
function SidePill({ side }: { side: string }) {
  const buy = side === "buy";
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-xs font-bold uppercase tracking-wide",
        buy ? "bg-sky-500/15 text-sky-700 dark:text-sky-300" : "bg-amber-500/20 text-amber-800 dark:text-amber-300",
      )}
      data-testid="side"
      data-side={buy ? "buy" : "sell"}
    >
      <span aria-hidden="true">{buy ? "↓" : "↑"}</span>
      {buy ? "acquisto" : "vendita"}
    </span>
  );
}

function Row({ e }: { e: RecentExecution }) {
  const rejected = e.kind === "rejected";
  const href = e.trade_key ? `/diario-operazioni/${encodeURIComponent(e.trade_key)}` : `/portafogli/${e.portfolio_id}`;
  return (
    <li
      className={cn(
        "space-y-0.5 border-l-4 py-2 pl-3",
        rejected ? "border-l-loss text-loss" : e.side === "buy" ? "border-l-sky-500" : "border-l-amber-500",
      )}
      data-kind={e.kind}
    >
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span className="text-muted">{formatDateTime(e.ts)}</span>
        <span className="font-medium">{e.portfolio_name ?? "—"}</span>
        {e.real && <RealMark />}
        {rejected && <Badge variant="destructive">Rifiutato</Badge>}
        <Link to={href} className="ml-auto text-xs text-accent hover:underline" aria-label={`Dettaglio ordine ${e.symbol} ${formatDateTime(e.ts)}`}>
          Dettaglio
        </Link>
      </div>
      <div className="flex flex-wrap items-center gap-x-2 num">
        <SidePill side={e.side} />
        <span className="font-semibold">{e.symbol}</span>
        {e.qty != null && <span>{formatQty(e.qty)}</span>}
        {e.qty == null && e.notional != null && <span>{formatMoney(e.notional, e.currency)}</span>}
        {e.price != null && <span>@ {formatMoney(e.price, e.currency)}</span>}
        {e.value != null && <span className="text-muted">= {formatMoney(e.value, e.currency)}</span>}
        {!rejected && e.closes && <Result e={e} />}
      </div>
      {rejected && e.reject_message && <RejectReason code={e.reject_code} message={e.reject_message} />}
    </li>
  );
}

/** «Ultimi eseguiti» (Matteo 10/12): the last filled orders of the dashboard's portfolios
 * with their rejects of the last 7 days (red), newest first, from the server; live
 * through the WebSocket (useRecentExecutions). */
export function RecentExecutions() {
  const { data, isError } = useRecentExecutions();
  const items = (data?.items ?? []).slice(0, RECENT_EXECUTIONS_LIMIT);
  return (
    <Card>
      <CardHeader>
        <CardTitle>Ultimi eseguiti</CardTitle>
      </CardHeader>
      <CardContent>
        {isError ? (
          <p className="text-sm text-loss">Impossibile caricare gli eseguiti</p>
        ) : !data ? (
          <p className="text-sm text-muted">Caricamento…</p>
        ) : items.length === 0 ? (
          <p className="text-sm text-muted">Nessun eseguito ancora</p>
        ) : (
          // no inner scrollbar (Matteo 10/12): every row is shown, the card grows with them
          <ul className="space-y-1 text-sm" aria-label="Ultimi eseguiti">
            {items.map((e) => (
              <Row key={e.order_id} e={e} />
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}
