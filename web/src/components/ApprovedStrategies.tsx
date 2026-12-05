import { ChevronRight } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { useStrategiesApproved } from "@/api/hooks/strategies";
import type { ApprovedPortfolio, ApprovedStrategy, StrategyPerformance } from "@/api/types";
import { StatusBadge } from "@/components/StatusBadge";
import { StrategyStatusBadge } from "@/components/StrategyStatusBadge";
import { SymbolList } from "@/components/SymbolList";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { formatDate, formatDateTime } from "@/lib/format";
import { STRATEGY_LABELS } from "@/lib/signals";
import { cn } from "@/lib/utils";

/** A group with more strategies than this starts collapsed (the first group is always open). */
const OPEN_UP_TO = 4;
/** Symbols shown on a collapsed row; the rest is «+N». */
const ROW_SYMBOLS = 5;
/** The columns of a strategy row from `md` up (header and rows share them). */
const GRID = "md:grid-cols-[1rem_minmax(0,15rem)_minmax(0,1fr)_minmax(0,1.2fr)_4.5rem_5.5rem] md:gap-x-3";

/** A value as the CEO wrote it, readable: yes/no, lists joined, objects as «k: v». */
function plain(v: unknown): string {
  if (v === true) return "sì";
  if (v === false) return "no";
  if (v == null) return "—";
  if (Array.isArray(v)) return v.map(plain).join(", ");
  if (typeof v === "object") return Object.entries(v as Record<string, unknown>).map(([k, x]) => `${label(k)}: ${plain(x)}`).join("; ");
  return String(v);
}

function label(key: string): string {
  return key.replace(/_/g, " ");
}

function entries(v: unknown): [string, unknown][] | null {
  return v && typeof v === "object" && !Array.isArray(v) ? Object.entries(v as Record<string, unknown>) : null;
}

/** The results rows of each strategy, by `ref:portfolio` (and by ref, for a strategy
 * without a portfolio). */
function tradedIndex(rows: StrategyPerformance[]): Map<string, StrategyPerformance> {
  const out = new Map<string, StrategyPerformance>();
  for (const r of rows) {
    if (r.ref == null) continue;
    out.set(`${r.ref}:${r.portfolio_id}`, r);
    if (!out.has(r.ref)) out.set(r.ref, r);
  }
  return out;
}

function portfolioTitle(p: ApprovedPortfolio): string {
  if (p.portfolio_name == null) return "Senza portafoglio indicato";
  return p.portfolio_code ? `${p.portfolio_name} (${p.portfolio_code})` : p.portfolio_name;
}

function family(s: ApprovedStrategy): string {
  return s.type ? (STRATEGY_LABELS[s.type] ?? s.type) : "—";
}

function Field({ name, children }: { name: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-0.5 sm:flex-row sm:gap-2">
      <dt className="shrink-0 text-xs text-muted sm:w-28 sm:pt-0.5">{name}</dt>
      <dd className="min-w-0 break-words text-sm">{children}</dd>
    </div>
  );
}

/** Everything the CEO wrote about one strategy: shown when its row is open. */
function Details({ s, traded, onShowResults }: {
  s: ApprovedStrategy;
  traded: StrategyPerformance | undefined;
  onShowResults: (row: StrategyPerformance) => void;
}) {
  const params = entries(s.params);
  const limits = entries(s.limits);
  return (
    <div className="space-y-3 pb-3 pl-3 pt-1 md:pl-7">
      <p className="text-sm">{s.name}</p>
      <dl className="space-y-1.5">
        <Field name="Famiglia">
          {s.type ? <span title={s.type}>{family(s)}</span> : "—"}
          {s.timeframe && <span className="text-muted">{` · barre ${s.timeframe}`}</span>}
        </Field>
        <Field name="Parametri">
          {params && params.length > 0 ? (
            <span className="num text-xs">{params.map(([k, v]) => `${k} ${plain(v)}`).join(" · ")}</span>
          ) : (
            <span className="text-muted">nessuno</span>
          )}
        </Field>
        <Field name="Simboli">
          <SymbolList symbols={s.symbols} max={s.symbols.length} empty="non indicati" label={`Simboli ${s.ref}`} />
        </Field>
        <Field name="Allocazione">
          {s.allocation ?? <span className="text-muted">non indicata nell'ultima allocazione</span>}
        </Field>
        <Field name="Approvata">
          {s.approved_at ? formatDateTime(s.approved_at) : "—"}
          {s.approver && <span className="text-muted">{` da ${s.approver}`}</span>}
          {s.updated_at && s.updated_at !== s.approved_at && (
            <span className="text-muted">{` · aggiornata ${formatDateTime(s.updated_at)}`}</span>
          )}
        </Field>
        <Field name="Limiti">
          {limits ? (
            <ul aria-label={`Limiti ${s.ref}`} className="space-y-0.5">
              {limits.map(([k, v]) => (
                <li key={k} className="break-words"><span className="text-muted">{`${label(k)}: `}</span>{plain(v)}</li>
              ))}
            </ul>
          ) : s.limits == null ? (
            <span className="text-muted">nessun limite scritto</span>
          ) : (
            plain(s.limits)
          )}
        </Field>
        {(s.summary || s.reason) && (
          <Field name="Decisione">
            {s.summary && <span className="block">{s.summary}</span>}
            {s.reason && <span className="block text-muted">{`Motivo: ${s.reason}`}</span>}
          </Field>
        )}
      </dl>
      {traded && (
        <Button variant="outline" size="sm" onClick={() => onShowResults(traded)}>
          {`Mostra risultati · ${traded.trades} ${traded.trades === 1 ? "operazione" : "operazioni"}`}
        </Button>
      )}
    </div>
  );
}

/** One strategy on one line: click it for everything else. */
function StrategyRow({ s, where, traded, onShowResults }: {
  s: ApprovedStrategy;
  where: string;
  traded: StrategyPerformance | undefined;
  onShowResults: (row: StrategyPerformance) => void;
}) {
  const [open, setOpen] = useState(false);
  return (
    <li aria-label={`${s.ref} ${where}`} className="border-b border-border last:border-0">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className={cn("grid w-full grid-cols-[1rem_minmax(0,1fr)] items-center gap-x-2 gap-y-1 rounded-sm px-1 py-2 text-left text-sm hover:bg-card/60 md:grid", GRID)}
      >
        <ChevronRight className={cn("h-4 w-4 text-muted transition-transform", open && "rotate-90")} aria-hidden />
        <span className="flex flex-wrap items-center gap-1.5">
          <span className="num font-semibold">{s.ref}</span>
          <StrategyStatusBadge status={s.status} />
          {traded ? (
            <StatusBadge tone="info">{`ha operato · ${traded.trades}`}</StatusBadge>
          ) : (
            <StatusBadge tone="neutral" title="in attesa del primo segnale">in attesa</StatusBadge>
          )}
        </span>
        <span className="col-start-2 truncate md:col-start-auto" title={s.type ?? undefined}>
          {family(s)}
          {s.timeframe && <span className="text-muted">{` · ${s.timeframe}`}</span>}
        </span>
        <span className="col-start-2 md:col-start-auto">
          <SymbolList symbols={s.symbols} max={ROW_SYMBOLS} empty="simboli non indicati" />
        </span>
        <span className="col-start-2 flex gap-3 text-xs text-muted md:contents">
          <span className="md:text-right md:text-sm md:text-fg">
            <span className="md:hidden">allocazione </span>
            <span className="num">{s.allocation ?? "—"}</span>
          </span>
          <span className="whitespace-nowrap md:text-right">
            <span className="md:hidden">approvata </span>
            <span className="num">{s.approved_at ? formatDate(s.approved_at) : "—"}</span>
          </span>
        </span>
      </button>
      {open && <Details s={s} traded={traded} onShowResults={onShowResults} />}
    </li>
  );
}

function PortfolioGroup({ p, startOpen, traded, onShowResults }: {
  p: ApprovedPortfolio;
  startOpen: boolean;
  traded: Map<string, StrategyPerformance>;
  onShowResults: (row: StrategyPerformance) => void;
}) {
  const [open, setOpen] = useState(startOpen);
  const title = portfolioTitle(p);
  const where = p.portfolio_name ?? "senza portafoglio";
  const tradedOf = (s: ApprovedStrategy) => traded.get(p.portfolio_id ? `${s.ref}:${p.portfolio_id}` : s.ref);
  const nTraded = p.strategies.filter((s) => tradedOf(s)).length;
  const n = p.strategies.length;
  return (
    <section aria-label={title} className="rounded-md border border-border">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 px-2 py-2">
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
          className="flex flex-wrap items-center gap-x-2 text-left text-sm font-semibold hover:text-accent"
        >
          <ChevronRight className={cn("h-4 w-4 shrink-0 text-muted transition-transform", open && "rotate-90")} aria-hidden />
          <span>{title}</span>
          <span className="w-full pl-6 font-normal text-muted sm:w-auto sm:pl-0">
            {`${n} ${n === 1 ? "strategia" : "strategie"} · ${nTraded} ${nTraded === 1 ? "ha" : "hanno"} operato`}
          </span>
        </button>
        {p.portfolio_id && (
          <Link to={`/portafogli/${p.portfolio_id}`} aria-label={`Apri ${title}`} className="pl-6 text-xs text-accent hover:underline sm:pl-0">
            apri il portafoglio
          </Link>
        )}
        {p.allocation && (
          <span className="basis-full pl-6 text-xs text-muted" title={p.allocation.summary}>
            {`Ultima allocazione: ${p.allocation.subject ?? p.allocation.ref ?? `decisione ${p.allocation.decision_id}`} · ${formatDate(p.allocation.at)}`}
          </span>
        )}
      </div>
      {open && (
        <div className="border-t border-border px-2">
          <div className={cn("hidden px-1 pt-2 text-xs text-muted md:grid", GRID)} aria-hidden>
            <span />
            <span>Strategia</span>
            <span>Famiglia</span>
            <span>Simboli</span>
            <span className="text-right">Allocazione</span>
            <span className="text-right">Approvata</span>
          </div>
          <ul aria-label={`Strategie ${title}`}>
            {p.strategies.map((s) => (
              <StrategyRow key={s.ref} s={s} where={where} traded={tradedOf(s)} onShowResults={onShowResults} />
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

/** «Approvate»: every strategy the CEO approved, one compact row each, grouped per portfolio;
 * a row opens on its details, and the ones that traded link to their results row. */
export function ApprovedStrategies({ results, onShowResults }: {
  results: StrategyPerformance[];
  onShowResults: (row: StrategyPerformance) => void;
}) {
  const { data, isError, isLoading } = useStrategiesApproved();
  const traded = tradedIndex(results);
  const portfolios = (data?.portfolios ?? []).filter((p) => p.strategies.length > 0);
  const n = portfolios.reduce((acc, p) => acc + p.strategies.length, 0);
  return (
    <Card className="mb-4">
      <CardContent className="space-y-4 pt-6">
        <div>
          <h2 className="text-lg font-semibold">{data && n > 0 ? `Strategie approvate (${n})` : "Strategie approvate"}</h2>
          <p className="text-xs text-muted">
            Le strategie che il CEO ha approvato e non ha poi sospeso, revocato o respinto, per portafoglio. Clic su una riga per parametri, limiti e decisione.
          </p>
        </div>
        {isError && <p className="text-loss">Impossibile caricare le strategie approvate</p>}
        {isLoading ? (
          <p className="text-sm text-muted">Caricamento…</p>
        ) : (
          data && (n === 0 ? (
            <p className="text-sm text-muted">Nessuna strategia approvata</p>
          ) : (
            <div className="space-y-3">
              {portfolios.map((p, i) => (
                <PortfolioGroup key={p.portfolio_id ?? "none"} p={p} startOpen={i === 0 || p.strategies.length <= OPEN_UP_TO}
                  traded={traded} onShowResults={onShowResults} />
              ))}
            </div>
          ))
        )}
      </CardContent>
    </Card>
  );
}
