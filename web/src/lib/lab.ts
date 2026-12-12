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

/** The longest one-line reason of a failed trial, «…» included. */
const REASON_MAX = 140;

/**
 * A failed trial's error in one line: a Python traceback's last line (the exception), otherwise the first line;
 * without the leading «CODE: » and cut to {@link REASON_MAX} characters.
 */
export function shortReason(error: string | null | undefined): string {
  const lines = (error ?? "").split("\n").map((l) => l.trim()).filter(Boolean);
  if (lines.length === 0) return "";
  const traceback = lines.some((l) => l.startsWith("Traceback (most recent call last)"));
  const line = (traceback ? lines[lines.length - 1] : lines[0]).replace(/^[A-Z_]+: /, "");
  return line.length > REASON_MAX ? `${line.slice(0, REASON_MAX - 1)}…` : line;
}

const pct = (v: string) => `${formatDecimal(v, 1)}%`;
/** Every metric a backtest returns (backend backtest.engine / portfolio), labelled and formatted. */
const METRICS: Record<string, { label: string; format: (v: string) => string }> = {
  total_return_pct: { label: "rendimento", format: (v) => formatPct(v, 1) },
  cagr_pct: { label: "rendimento annuo", format: (v) => formatPct(v, 1) },
  max_drawdown_pct: { label: "perdita massima", format: pct },
  sharpe: { label: "Sharpe", format: (v) => formatDecimal(v, 2) },
  win_rate_pct: { label: "vincenti", format: (v) => `${formatDecimal(v, 0)}%` },
  trades: { label: "operazioni", format: (v) => v },
  exposure_pct: { label: "esposizione", format: pct },
  session_closes: { label: "chiusure a fine seduta", format: (v) => v },
};

/** All of a run's metrics as label and value: the known ones first, in a fixed order, then any other as it is. */
export function metricsList(m: Record<string, string | number> | null): { key: string; label: string; value: string }[] {
  if (!m) return [];
  const known = Object.keys(METRICS).filter((k) => m[k] != null);
  const other = Object.keys(m).filter((k) => !(k in METRICS) && m[k] != null);
  return [...known, ...other].map((k) => {
    const v = String(m[k]);
    const spec = METRICS[k];
    return { key: k, label: spec?.label ?? k, value: spec ? spec.format(v) : v };
  });
}

/** Why a trial ended (`LabTrial.motivo`), as the pages write it. */
export const TRIAL_END: Record<string, string> = {
  new: "promossa a «new»",
  new_reale: "promossa a «new_reale»",
  ritirata: "ritirata",
  respinta: "respinta",
  stallo: "60 giorni di borsa senza i criteri",
  "oltre i posti": "oltre i 5 posti",
  "stato sconosciuto": "decisione del CEO non più leggibile",
};
