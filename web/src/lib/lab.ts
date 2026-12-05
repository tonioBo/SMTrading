/** «Sperimentatore»: the promotion criteria in words and bars, a run's metrics in words. */
import type { LabCriteria } from "@/api/types";
import { formatDecimal, formatPct } from "@/lib/format";

/** The promotion criteria (backend lab.criteria): a sperimentale becomes «new» when all hold. */
export const CRITERIA = { days: 20, trades: 10, maxDrawdownPct: 10, minLiveVsHoldout: 0.5, shareEur: 4000, slots: 5 };

const num = (v: string | number | null | undefined): number | null => {
  if (v == null || v === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
};

/** «rendimento +4,2% · perdita massima 3,1% · 12 operazioni · vincenti 58%» of a run's metrics. */
export function metricsText(m: Record<string, string | number> | null): string {
  if (!m) return "nessuna metrica";
  const parts: string[] = [];
  if (m.total_return_pct != null) parts.push(`rendimento ${formatPct(String(m.total_return_pct), 1)}`);
  if (m.max_drawdown_pct != null) parts.push(`perdita massima ${formatDecimal(String(m.max_drawdown_pct), 1)}%`);
  if (m.trades != null) parts.push(`${m.trades} ${Number(m.trades) === 1 ? "operazione" : "operazioni"}`);
  if (m.win_rate_pct != null) parts.push(`vincenti ${formatDecimal(String(m.win_rate_pct), 0)}%`);
  if (m.sharpe != null) parts.push(`Sharpe ${formatDecimal(String(m.sharpe), 2)}`);
  return parts.join(" · ") || "nessuna metrica";
}

interface CriterionView {
  key: string;
  text: string;
  /** 0..1 toward the bar (drawdown: how much of the 10% is used) */
  fill: number;
  met: boolean;
}

/** The criteria of §8 as «12/20 giorni · 6/10 operazioni · netto +2,1% · drawdown 3,0%/10% · vivo/storico 0,80». */
export function criteriaView(c: LabCriteria): CriterionView[] {
  const net = num(c.net_pnl_eur) ?? 0;
  const netPct = (net / CRITERIA.shareEur) * 100;
  const dd = num(c.max_drawdown_pct) ?? 0;
  const ratio = num(c.live_vs_holdout);
  const clamp = (x: number) => Math.max(0, Math.min(1, x));
  return [
    { key: "giorni", text: `${c.trading_days}/${CRITERIA.days} giorni`, fill: clamp(c.trading_days / CRITERIA.days), met: c.met.giorni === true },
    { key: "operazioni", text: `${c.closed_trades}/${CRITERIA.trades} operazioni`, fill: clamp(c.closed_trades / CRITERIA.trades), met: c.met.operazioni === true },
    { key: "netto", text: `netto ${formatPct(netPct.toFixed(4), 1)}`, fill: net > 0 ? 1 : 0, met: c.met.netto === true },
    { key: "drawdown", text: `drawdown ${formatDecimal(dd.toFixed(4), 1)}%/${CRITERIA.maxDrawdownPct}%`, fill: clamp(dd / CRITERIA.maxDrawdownPct), met: c.met.drawdown === true },
    {
      key: "vivo_vs_storico",
      text: ratio == null ? `vivo/storico — (servono ${CRITERIA.trades} operazioni)` : `vivo/storico ${formatDecimal(ratio.toFixed(4), 2)}`,
      fill: ratio == null ? 0 : clamp(ratio / CRITERIA.minLiveVsHoldout),
      met: c.met.vivo_vs_storico === true,
    },
  ];
}
