import { useIntradayAccounts } from "@/api/hooks/intraday";
import type { IntradayAccount, IntradayAccountPortfolio } from "@/api/types";
import { StatusBadge } from "@/components/StatusBadge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { formatDateTime, formatMoney } from "@/lib/format";

const inDay = (p: IntradayAccountPortfolio) => p.intraday_enabled || p.auto_rules_enabled;

/** «potere d'acquisto 25.000,00 $ · margine ×2 · letto alle 10:30» (broker account state). */
function accountLine(a: IntradayAccount): string {
  const parts = [a.buying_power == null ? "potere d'acquisto non noto" : `potere d'acquisto ${formatMoney(a.buying_power, "USD")}`];
  if (a.multiplier != null) parts.push(`margine ×${Number(a.multiplier)}`);
  if (a.read_at == null) parts.push("non letto");
  else parts.push(a.fresh ? `letto alle ${formatDateTime(a.read_at).slice(11, 16)}` : "non letto di recente");
  return parts.join(" · ");
}

/** The day trades of a portfolio in day mode, as information only (no cap since 03/12/2026). */
function countLine(p: IntradayAccountPortfolio): string {
  const line = `operazioni di giornata nelle ultime 5 sedute: ${p.used ?? 0}`;
  return p.pending ? `${line} · ${p.pending} in corso` : line;
}

function AccountBox({ a }: { a: IntradayAccount }) {
  const rows = a.portfolios.filter(inDay);
  const blocked = a.trading_blocked === true || a.account_blocked === true;
  return (
    <section aria-label={`Conto e operazioni di giornata ${a.link_name}`} className="space-y-2 rounded-lg border border-border p-3 text-sm">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="font-medium">{a.link_name}</span>
        {blocked && <StatusBadge tone="danger">bloccato dal broker</StatusBadge>}
      </div>
      <p className="num">{accountLine(a)}</p>
      <p className="text-muted">{a.margin ? `leva disponibile ${Number(a.multiplier)}×` : "senza leva"}</p>
      <ul className="space-y-1">
        {rows.map((p) => (
          <li key={p.portfolio_id} className="flex flex-wrap gap-x-3">
            <span className="font-medium">{p.portfolio_name}</span>
            <span className="num text-muted">{`leva in giornata ${Number(p.day_leverage)}`}</span>
            <span className="num text-muted">{countLine(p)}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** «Conto e operazioni di giornata»: one box per broker link with a portfolio in day mode. */
export function DayAccountBoxes() {
  const { data } = useIntradayAccounts();
  const links = (data ?? []).filter((a) => a.portfolios.some(inDay));
  if (links.length === 0) return null;
  return (
    <Card>
      <CardHeader>
        <CardTitle>Conto e operazioni di giornata</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        {links.map((a) => (
          <AccountBox key={a.link_id} a={a} />
        ))}
      </CardContent>
    </Card>
  );
}
