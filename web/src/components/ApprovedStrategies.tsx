import { Link } from "react-router-dom";
import { useStrategiesApproved } from "@/api/hooks/strategies";
import type { ApprovedPortfolio, ApprovedStrategy, StrategyPerformance } from "@/api/types";
import { StatusBadge, type StatusTone } from "@/components/StatusBadge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { formatDateTime } from "@/lib/format";
import { STRATEGY_LABELS } from "@/lib/signals";

const STATUS_TONE: Record<string, StatusTone> = { approvata: "ok", modificata: "ok" };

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

function Field({ name, children }: { name: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-0.5 sm:flex-row sm:gap-2">
      <dt className="shrink-0 text-xs text-muted sm:w-28 sm:pt-0.5">{name}</dt>
      <dd className="min-w-0 break-words text-sm">{children}</dd>
    </div>
  );
}

function StrategyCard({ s, portfolio, traded, onShowResults }: {
  s: ApprovedStrategy;
  portfolio: ApprovedPortfolio;
  traded: StrategyPerformance | undefined;
  onShowResults: (row: StrategyPerformance) => void;
}) {
  const params = entries(s.params);
  const limits = entries(s.limits);
  const where = portfolio.portfolio_name ?? "senza portafoglio";
  return (
    <article aria-label={`${s.ref} ${where}`} className="rounded-md border border-border p-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="num font-semibold">{s.ref}</span>
        <StatusBadge tone={STATUS_TONE[s.status] ?? "neutral"}>{s.status}</StatusBadge>
        {traded ? (
          <Button variant="link" size="sm" className="h-auto whitespace-normal p-0 text-left" onClick={() => onShowResults(traded)}>
            {`ha operato · ${traded.trades} ${traded.trades === 1 ? "operazione" : "operazioni"} · vedi risultati`}
          </Button>
        ) : (
          <StatusBadge tone="info">in attesa del primo segnale</StatusBadge>
        )}
      </div>
      <p className="mt-1 text-sm text-muted">{s.name}</p>
      <dl className="mt-3 space-y-1.5">
        <Field name="Famiglia">
          {s.type ? <span title={s.type}>{STRATEGY_LABELS[s.type] ?? s.type}</span> : "—"}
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
          {s.symbols.length === 0 ? (
            <span className="text-muted">non indicati</span>
          ) : (
            <span className="flex flex-wrap gap-1">
              {s.symbols.map((sym) => (
                <span key={sym} className="num rounded border border-border px-1.5 text-xs">{sym}</span>
              ))}
            </span>
          )}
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
      </dl>
      <details className="mt-2 text-sm">
        <summary className="cursor-pointer text-xs text-accent">Limiti e decisione del CEO</summary>
        <div className="mt-2 space-y-2">
          {limits ? (
            <ul aria-label={`Limiti ${s.ref}`} className="space-y-0.5 text-xs">
              {limits.map(([k, v]) => (
                <li key={k} className="break-words"><span className="text-muted">{`${label(k)}: `}</span>{plain(v)}</li>
              ))}
            </ul>
          ) : (
            <p className="text-xs">{s.limits == null ? <span className="text-muted">Nessun limite scritto</span> : plain(s.limits)}</p>
          )}
          {s.summary && <p className="text-xs">{s.summary}</p>}
          {s.reason && <p className="text-xs text-muted">{`Motivo: ${s.reason}`}</p>}
        </div>
      </details>
    </article>
  );
}

function PortfolioBlock({ p, strategies, traded, onShowResults }: {
  p: ApprovedPortfolio;
  strategies: ApprovedStrategy[];
  traded: Map<string, StrategyPerformance>;
  onShowResults: (row: StrategyPerformance) => void;
}) {
  return (
    <section aria-label={portfolioTitle(p)} className="space-y-2">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <h4 className="text-sm font-semibold">
          {p.portfolio_id ? (
            <Link to={`/portafogli/${p.portfolio_id}`} className="text-accent hover:underline">{portfolioTitle(p)}</Link>
          ) : portfolioTitle(p)}
        </h4>
        {p.allocation && (
          <span className="text-xs text-muted" title={p.allocation.summary}>
            {`Ultima allocazione: ${p.allocation.subject ?? p.allocation.ref ?? `decisione ${p.allocation.decision_id}`} · ${formatDateTime(p.allocation.at)}`}
          </span>
        )}
      </div>
      <div className="grid gap-3 lg:grid-cols-2">
        {strategies.map((s) => (
          <StrategyCard key={s.ref} s={s} portfolio={p} onShowResults={onShowResults}
            traded={traded.get(p.portfolio_id ? `${s.ref}:${p.portfolio_id}` : s.ref)} />
        ))}
      </div>
    </section>
  );
}

function Group({ title, empty, portfolios, pick, traded, onShowResults }: {
  title: string;
  empty: string;
  portfolios: ApprovedPortfolio[];
  pick: (p: ApprovedPortfolio) => ApprovedStrategy[];
  traded: Map<string, StrategyPerformance>;
  onShowResults: (row: StrategyPerformance) => void;
}) {
  const blocks = portfolios.map((p) => [p, pick(p)] as const).filter(([, list]) => list.length > 0);
  const n = blocks.reduce((acc, [, list]) => acc + list.length, 0);
  return (
    <div className="space-y-4">
      <h3 className="text-base font-semibold">{`${title} (${n})`}</h3>
      {n === 0 ? (
        <p className="text-sm text-muted">{empty}</p>
      ) : (
        blocks.map(([p, list]) => (
          <PortfolioBlock key={p.portfolio_id ?? "none"} p={p} strategies={list} traded={traded} onShowResults={onShowResults} />
        ))
      )}
    </div>
  );
}

/** «Approvate»: every strategy the CEO approved, per portfolio, the ones still waiting for
 * their first signal first; the ones that traded link to their results row. */
export function ApprovedStrategies({ results, onShowResults }: {
  results: StrategyPerformance[];
  onShowResults: (row: StrategyPerformance) => void;
}) {
  const { data, isError, isLoading } = useStrategiesApproved();
  const traded = tradedIndex(results);
  const isTraded = (p: ApprovedPortfolio, s: ApprovedStrategy) =>
    traded.has(p.portfolio_id ? `${s.ref}:${p.portfolio_id}` : s.ref);
  const portfolios = data?.portfolios ?? [];
  return (
    <Card className="mb-4">
      <CardContent className="space-y-6 pt-6">
        <div>
          <h2 className="text-lg font-semibold">Strategie approvate</h2>
          <p className="text-xs text-muted">
            Le strategie che il CEO ha approvato e non ha poi sospeso, revocato o respinto, per portafoglio, con i limiti come li ha scritti e la quota dell'ultima allocazione.
          </p>
        </div>
        {isError && <p className="text-loss">Impossibile caricare le strategie approvate</p>}
        {isLoading ? (
          <p className="text-sm text-muted">Caricamento…</p>
        ) : (
          data && (portfolios.length === 0 ? (
            <p className="text-sm text-muted">Nessuna strategia approvata</p>
          ) : (
            <>
              <Group title="Approvate, in attesa del primo segnale" empty="Tutte le strategie approvate hanno già operato"
                portfolios={portfolios} pick={(p) => p.strategies.filter((s) => !isTraded(p, s))}
                traded={traded} onShowResults={onShowResults} />
              <Group title="Approvate che hanno già operato" empty="Nessuna strategia approvata ha ancora operato"
                portfolios={portfolios} pick={(p) => p.strategies.filter((s) => isTraded(p, s))}
                traded={traded} onShowResults={onShowResults} />
            </>
          ))
        )}
      </CardContent>
    </Card>
  );
}
