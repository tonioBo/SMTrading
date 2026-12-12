import { ChevronRight } from "lucide-react";
import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { useLabCode, useLabOverview } from "@/api/hooks/lab";
import type { LabCriteria, LabOverview, LabRecentRun, LabRunSummary, LabStrategy } from "@/api/types";
import { ContiReali } from "@/components/ContiReali";
import { LabGuardBox } from "@/components/LabGuardBox";
import { Linea } from "@/components/Linea";
import { Money } from "@/components/Money";
import { PageHeader } from "@/components/PageHeader";
import { Pnl } from "@/components/Pnl";
import { StatusBadge, type StatusTone } from "@/components/StatusBadge";
import { StrategyStatusBadge } from "@/components/StrategyStatusBadge";
import { SymbolList } from "@/components/SymbolList";
import { Card, CardContent } from "@/components/ui/card";
import { formatDateTime, formatDecimal, formatQty } from "@/lib/format";
import { CRITERIA, criteriaView, metricsList, metricsText, shortReason, TRIAL_END } from "@/lib/lab";
import { cn } from "@/lib/utils";

/** Symbols shown on a collapsed row; the rest is «+N». */
const ROW_SYMBOLS = 6;

const SIGNAL_WORDS: Record<string, string> = { buy: "compra", sell: "vende", hold: "tiene" };
const NIGHT: Record<string, { label: string; tone: StatusTone }> = {
  ok: { label: "ok", tone: "ok" },
  errore: { label: "codice in errore", tone: "danger" },
  gabbia_ferma: { label: "gabbia ferma", tone: "warn" },
};
const LOOKAHEAD: Record<string, string> = {
  sbirciata: "guarda il futuro",
  non_deterministico: "non dà sempre lo stesso risultato",
  errore: "errore del codice",
};
const RUN_STATUS: Record<string, { label: string; tone: StatusTone }> = {
  queued: { label: "in coda", tone: "neutral" },
  running: { label: "in corso", tone: "info" },
  completed: { label: "completata", tone: "ok" },
  failed: { label: "respinta", tone: "danger" },
};
const SETS: Record<string, string> = {
  bars_1d: "barre giornaliere",
  bars_1m: "barre al minuto",
  ticks: "prezzi uno a uno",
  news: "notizie",
  macro: "dati macro",
  sentiment: "sentiment",
  predictions: "mercati di previsione",
  events: "calendari",
};

/** A day «YYYY-MM-DD» as «dd/MM/yyyy». */
function day(iso: string | null | undefined): string {
  if (!iso) return "—";
  const [y, m, d] = iso.split("-");
  return d ? `${d}/${m}/${y}` : iso;
}

function runKind(kind: string | null): string {
  return kind === "holdout" ? "prova finale" : "prova sullo storico";
}

function CriteriaBars({ c, refName, promoted }: { c: LabCriteria; refName: string; promoted: boolean }) {
  const items = criteriaView(c);
  return (
    <div className="space-y-1.5">
      <ul aria-label={`Criteri ${refName}`} className="grid gap-x-4 gap-y-1.5 sm:grid-cols-2 lg:grid-cols-5">
        {items.map((it) => (
          <li key={it.key} className="min-w-0">
            <span className={cn("num block text-xs", it.met ? "text-gain" : "text-fg")}>{it.text}</span>
            <span className="mt-0.5 block h-1.5 overflow-hidden rounded-full bg-border" aria-hidden>
              <span
                className={cn("block h-full rounded-full", it.key === "drawdown" ? (it.met ? "bg-gain" : "bg-loss") : it.met ? "bg-gain" : "bg-accent")}
                style={{ width: `${Math.round(it.fill * 100)}%` }}
              />
            </span>
          </li>
        ))}
      </ul>
      <p className="text-xs text-muted">
        {promoted
          ? c.all_met
            ? "Criteri ancora rispettati."
            : "Criteri non più tutti rispettati: il CEO valuta se ritirarla."
          : c.all_met
          ? "Tutti i criteri rispettati: il CEO può promuoverla a «new»."
          : c.stale
            ? "Da 60 giorni di borsa senza rispettare i criteri: il CEO valuta se ritirarla."
            : "La promozione a «new» richiede tutti i criteri."}
        {c.reale_ready && " Secondo periodo superato: il CEO può chiedere i conti reali, poi serve il tuo sì."}
      </p>
    </div>
  );
}

function Field({ name, children }: { name: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-0.5 sm:flex-row sm:gap-2">
      <dt className="shrink-0 text-xs text-muted sm:w-40 sm:pt-0.5">{name}</dt>
      <dd className="min-w-0 break-words text-sm">{children}</dd>
    </div>
  );
}

/** A trial's whole error, read only: monospace, its lines kept, scrolling past a fixed height. */
function FullError({ text, label }: { text: string; label: string }) {
  return (
    <pre
      aria-label={label}
      className="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-md border border-loss/40 bg-card p-3 font-mono text-xs leading-5 text-fg"
    >
      {text}
    </pre>
  );
}

/** A failed trial's error in one line; the whole text (a traceback, say) behind a button, when there is more. */
function ErrorText({ error, refName }: { error: string; refName: string }) {
  const [open, setOpen] = useState(false);
  const reason = shortReason(error);
  const more = reason !== error.trim();
  return (
    <span className="block w-full space-y-1">
      <span className="block text-xs text-loss">{reason}</span>
      {more && (
        <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className="text-xs text-accent hover:underline">
          {open ? "Nascondi l'errore completo" : "Mostra l'errore completo"}
        </button>
      )}
      {more && open && <FullError text={error} label={`Errore completo ${refName}`} />}
    </span>
  );
}

function RunLine({ run, refName }: { run: LabRunSummary | null; refName: string }) {
  if (!run) return <span className="text-muted">non ancora fatta</span>;
  const st = RUN_STATUS[run.status] ?? { label: run.status, tone: "neutral" as StatusTone };
  return (
    <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
      <StatusBadge tone={st.tone}>{st.label}</StatusBadge>
      <span className="num text-xs text-muted">{`${day(run.from_date)} – ${day(run.to_date)}`}</span>
      {run.status === "completed" && <span className="num text-xs">{metricsText(run.metrics)}</span>}
      {run.error && <ErrorText error={run.error} refName={refName} />}
    </span>
  );
}

/** The frozen code, read only: shown on demand, with its SHA-256. */
function CodeBlock({ s }: { s: LabStrategy }) {
  const [open, setOpen] = useState(false);
  const code = useLabCode(s.ref, open);
  return (
    <div className="space-y-1">
      <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className="text-xs text-accent hover:underline">
        {open ? "Nascondi il codice" : "Mostra il codice"}
      </button>
      <p className="break-all font-mono text-[11px] text-muted" title="impronta SHA-256: lo stesso codice ha sempre la stessa impronta">{`impronta ${s.sha256}`}</p>
      {open &&
        (code.isError ? (
          <p className="text-xs text-loss">Impossibile leggere il codice</p>
        ) : !code.data ? (
          <p className="text-xs text-muted">Caricamento…</p>
        ) : (
          <pre aria-label={`Codice ${s.ref}`} className="max-h-[32rem] overflow-auto rounded-md border border-border bg-card p-3 font-mono text-xs leading-5">
            <code>{code.data.code}</code>
          </pre>
        ))}
    </div>
  );
}

function Details({ s }: { s: LabStrategy }) {
  return (
    <div className="space-y-3 pb-3 pl-3 pt-1 md:pl-7">
      {s.description && <p className="text-sm">{s.description}</p>}
      <dl className="space-y-1.5">
        <Field name="Simboli">
          <SymbolList symbols={s.universe} max={s.universe.length} label={`Simboli ${s.ref}`} />
        </Field>
        <Field name="Dati letti">
          {s.sets.map((x) => SETS[x] ?? x).join(", ") || "—"}
          {s.macro_series.length > 0 && <span className="text-muted">{` (${s.macro_series.join(", ")})`}</span>}
        </Field>
        <Field name="Stop dell'ordine">{s.stop_pct != null ? `${formatDecimal(String(s.stop_pct), 1)}%` : "nessuno"}</Field>
        <Field name="Scritta">{formatDateTime(s.created_at)}</Field>
        {s.since && <Field name="Nello stato attuale da">{formatDateTime(s.since)}</Field>}
        {s.promoted_at && <Field name="Promossa «new»">{formatDateTime(s.promoted_at)}</Field>}
        {s.retired_at && <Field name={s.status === "respinta" ? "Respinta" : "Ritirata"}>{formatDateTime(s.retired_at)}</Field>}
        {s.reason && <Field name="Decisione del CEO">{s.reason}</Field>}
        <Field name="Prova sullo storico"><RunLine run={s.development} refName={s.ref} /></Field>
        <Field name="Prova finale (ultimi 12 mesi)"><RunLine run={s.holdout} refName={`${s.ref} prova finale`} /></Field>
        {s.active && (
          <Field name={s.signals_day ? `Segnali della notte del ${day(s.signals_day)}` : "Segnali della notte"}>
            {s.signals.length === 0 ? (
              <span className="text-muted">nessun segnale ancora</span>
            ) : (
              <span className="flex flex-wrap gap-1.5" aria-label={`Segnali ${s.ref}`}>
                {s.signals.map((x) => (
                  <StatusBadge key={x.symbol} tone={x.signal === "buy" ? "ok" : x.signal === "sell" ? "warn" : "neutral"}>
                    {`${x.symbol} ${SIGNAL_WORDS[x.signal] ?? x.signal}`}
                  </StatusBadge>
                ))}
              </span>
            )}
            {s.nights_without_signals > 0 && (
              <span className="block text-xs text-warn">{`${s.nights_without_signals} ${s.nights_without_signals === 1 ? "notte" : "notti"} di fila senza segnali: niente nuovi ingressi da questa strategia`}</span>
            )}
          </Field>
        )}
        <Field name="Codice"><CodeBlock s={s} /></Field>
      </dl>
    </div>
  );
}

function StrategyItem({ s, withCriteria }: { s: LabStrategy; withCriteria: boolean }) {
  const [open, setOpen] = useState(false);
  return (
    <li aria-label={s.ref} className="border-b border-border py-1 last:border-0">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="grid w-full grid-cols-[1rem_minmax(0,1fr)] items-center gap-x-2 gap-y-1 rounded-sm px-1 py-2 text-left text-sm hover:bg-card/60 md:grid-cols-[1rem_minmax(0,14rem)_minmax(0,1fr)_minmax(0,16rem)] md:gap-x-3"
      >
        <ChevronRight className={cn("h-4 w-4 text-muted transition-transform", open && "rotate-90")} aria-hidden />
        <span className="flex flex-wrap items-center gap-1.5">
          <span className="num font-semibold">{s.ref}</span>
          <StrategyStatusBadge status={s.status} />
          {s.over_cap && <StatusBadge tone="warn" title="già 5 sperimentali: ignorata finché un posto si libera">oltre il limite</StatusBadge>}
        </span>
        <span className="col-start-2 truncate md:col-start-auto" title={s.description ?? undefined}>
          {s.description ?? "—"}
        </span>
        <span className="col-start-2 md:col-start-auto">
          <SymbolList symbols={s.universe} max={ROW_SYMBOLS} />
        </span>
      </button>
      {withCriteria && s.criteria && (
        <div className="pb-2 pl-7 pr-1">
          <CriteriaBars c={s.criteria} refName={s.ref} promoted={s.status === "new" || s.status === "new_reale"} />
        </div>
      )}
      {s.consenso && (
        <div className="pb-2 pl-7 pr-1">
          <ContiReali
            refName={s.ref}
            nome={s.description ?? s.ref}
            consenso={s.consenso}
            note={s.criteria?.reale_ready ? undefined : "Attenzione: il secondo periodo di prova (20 giorni di borsa da «new» con i criteri rispettati) non risulta superato."}
          />
        </div>
      )}
      {withCriteria && !s.criteria && <p className="pb-2 pl-7 text-xs text-muted">Criteri non ancora misurati</p>}
      {open && <Details s={s} />}
    </li>
  );
}

function Section({ title, note, children }: { title: string; note?: ReactNode; children: ReactNode }) {
  return (
    <Card role="region" aria-label={title}>
      <CardContent className="space-y-2 pt-6">
        <h2 className="text-lg font-semibold">{title}</h2>
        {note && <p className="text-xs text-muted">{note}</p>}
        {children}
      </CardContent>
    </Card>
  );
}

function StrategyList({ items, empty, withCriteria = false, label }: { items: LabStrategy[]; empty: string; withCriteria?: boolean; label: string }) {
  if (items.length === 0) return <p className="text-sm text-muted">{empty}</p>;
  return (
    <ul aria-label={label}>
      {items.map((s) => (
        <StrategyItem key={s.ref} s={s} withCriteria={withCriteria} />
      ))}
    </ul>
  );
}

/** The few metrics worth a compact row: return, max drawdown, trades. */
function keyMetrics(m: Record<string, string | number> | null): string {
  if (!m) return "nessuna metrica";
  const { total_return_pct, max_drawdown_pct, trades } = m;
  return metricsText({
    ...(total_return_pct != null && { total_return_pct }),
    ...(max_drawdown_pct != null && { max_drawdown_pct }),
    ...(trades != null && { trades }),
  });
}

/** One trial: a compact row (strategy, kind, outcome, date, key metrics or the reason in one line); opened, every detail. */
function RunItem({ r }: { r: LabRecentRun }) {
  const [open, setOpen] = useState(false);
  const st = RUN_STATUS[r.status] ?? { label: r.status, tone: "neutral" as StatusTone };
  const ref = r.lab_ref ?? "—";
  const metrics = metricsList(r.metrics);
  return (
    <li className="border-t border-border first:border-t-0">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="grid w-full grid-cols-[1rem_minmax(0,1fr)_auto] items-center gap-x-2 gap-y-0.5 rounded-sm px-1 py-1.5 text-left text-sm hover:bg-card/60"
      >
        <ChevronRight className={cn("h-4 w-4 text-muted transition-transform", open && "rotate-90")} aria-hidden />
        <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5">
          <span className="num font-semibold">{ref}</span>
          <span className="text-muted">{runKind(r.kind)}</span>
          <StatusBadge tone={st.tone}>{st.label}</StatusBadge>
          {r.lookahead && <StatusBadge tone="danger">{LOOKAHEAD[r.lookahead] ?? r.lookahead}</StatusBadge>}
        </span>
        <span className="num text-xs text-muted">{formatDateTime(r.finished_at ?? r.created_at)}</span>
        {r.status === "completed" && <span className="num col-start-2 col-end-4 truncate text-xs">{keyMetrics(r.metrics)}</span>}
        {r.error && (
          <span className="col-start-2 col-end-4 truncate text-xs text-loss" title={shortReason(r.error)}>
            {shortReason(r.error)}
          </span>
        )}
      </button>
      {open && (
        <dl className="space-y-1.5 pb-3 pl-7 pr-1 pt-1">
          <Field name="Tipo">{runKind(r.kind)}</Field>
          <Field name="Periodo provato"><span className="num">{`${day(r.from_date)} – ${day(r.to_date)}`}</span></Field>
          <Field name="Chiesta"><span className="num">{formatDateTime(r.created_at)}</span></Field>
          {r.finished_at && <Field name="Finita"><span className="num">{formatDateTime(r.finished_at)}</span></Field>}
          {r.lookahead && <Field name="Motivo del rifiuto">{LOOKAHEAD[r.lookahead] ?? r.lookahead}</Field>}
          {metrics.length > 0 && (
            <Field name="Metriche">
              <dl aria-label={`Metriche ${ref}`} className="grid grid-cols-[minmax(0,auto)_minmax(0,1fr)] gap-x-4 gap-y-0.5">
                {metrics.map((x) => (
                  <div key={x.key} className="contents">
                    <dt className="text-xs text-muted">{x.label}</dt>
                    <dd className="num text-xs">{x.value}</dd>
                  </div>
                ))}
              </dl>
            </Field>
          )}
          {r.error && (
            <Field name="Errore">
              <FullError text={r.error} label={`Errore completo ${ref}`} />
            </Field>
          )}
        </dl>
      )}
    </li>
  );
}

function RecentRuns({ runs }: { runs: LabRecentRun[] }) {
  if (runs.length === 0) return null;
  return (
    <div className="space-y-1 pt-2">
      <h3 className="text-sm font-semibold">Ultime prove</h3>
      <ul aria-label="Ultime prove">
        {runs.map((r) => (
          <RunItem key={r.backtest_id} r={r} />
        ))}
      </ul>
    </div>
  );
}


function Prove({ prove }: { prove: LabOverview["prove"] }) {
  if (!prove || prove.items.length === 0) return <p className="text-sm text-muted">Nessuna prova ancora: ogni strategia approvata come sperimentale riceve il suo portafoglio nascosto.</p>;
  return (
    <div className="space-y-2">
      <dl className="grid grid-cols-[minmax(0,auto)_minmax(0,1fr)] gap-x-4 gap-y-1 text-sm">
        <dt className="text-muted">Prove in corso</dt>
        <dd className="num">{prove.aperte}</dd>
        <dt className="text-muted">Valore delle prove in corso</dt>
        <dd>
          <Money value={prove.totale_eur} />
          <span className="text-xs text-muted">{" su "}</span>
          <Money value={prove.capitale_eur} />
        </dd>
      </dl>
      <ul aria-label="Prove del Laboratorio" className="space-y-1 text-sm">
        {prove.items.map((t) => (
          <li key={t.portfolio_id} className="flex flex-wrap items-center gap-x-3 gap-y-0.5 border-t border-border py-1 first:border-t-0">
            <span className="num font-semibold">{t.ref}</span>
            <Link to={`/portafogli/${t.portfolio_id}`} className="text-accent hover:underline">{t.name ?? t.ref}</Link>
            <span className="text-xs text-muted">
              {t.finita_at
                ? `dal ${day(t.iniziata_at)} al ${day(t.finita_at)} · ${TRIAL_END[t.motivo ?? ""] ?? t.motivo ?? "finita"}${t.archiviata ? " · archiviato" : " · chiusura delle posizioni in corso"}`
                : `dal ${day(t.iniziata_at)} · ${t.positions} ${t.positions === 1 ? "posizione aperta" : "posizioni aperte"}`}
            </span>
            <Linea points={t.linea} label={`Andamento di ${t.ref}`} />
            <span className="ml-auto"><Money value={t.equity_eur} /></span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function Laboratorio({ lab }: { lab: LabOverview["laboratorio"] }) {
  if (!lab) return <p className="text-sm text-muted">Il portafoglio Laboratorio non c'è ancora.</p>;
  return (
    <div className="space-y-2">
      <dl className="grid grid-cols-[minmax(0,auto)_minmax(0,1fr)] gap-x-4 gap-y-1 text-sm">
        <dt className="text-muted">Valore</dt>
        <dd><Money value={lab.equity_eur} /></dd>
        <dt className="text-muted">Liquidità</dt>
        <dd><Money value={lab.cash_eur} /></dd>
        <dt className="text-muted">Posizioni aperte</dt>
        <dd className="num">{lab.positions.length}</dd>
      </dl>
      {lab.positions.length > 0 && (
        <ul aria-label="Posizioni del Laboratorio" className="space-y-1 text-sm">
          {lab.positions.map((p) => (
            <li key={p.symbol} className="flex flex-wrap items-center gap-x-3 border-t border-border py-1 first:border-t-0">
              <span className="num font-medium">{p.symbol}</span>
              <span className="num text-muted">{formatQty(p.qty)}</span>
              <span className="ml-auto"><Money value={p.market_value_eur} /></span>
              <Pnl value={p.unrealized_pnl_eur} />
            </li>
          ))}
        </ul>
      )}
      <Link to={`/portafogli/${lab.portfolio_id}`} className="text-sm text-accent hover:underline">
        {`Apri ${lab.name}${lab.code ? ` (${lab.code})` : ""}`}
      </Link>
    </div>
  );
}

function Consumption({ data }: { data: LabOverview }) {
  const { cage, consumption } = data;
  const cageText = cage.up == null ? "nessuna notte ancora" : cage.up ? "attiva" : "ferma";
  return (
    <div className="space-y-3">
      <dl className="grid grid-cols-[minmax(0,auto)_minmax(0,1fr)] gap-x-4 gap-y-1 text-sm">
        <dt className="text-muted">Tentativi del mese</dt>
        <dd>
          <span className="num">{consumption.attempts_this_month}</span>
          <span className="text-xs text-muted"> · ogni codice nuovo alza la soglia di approvazione del CEO</span>
        </dd>
        <dt className="text-muted">Prove di oggi</dt>
        <dd className="num">{consumption.runs_today}</dd>
        <dt className="text-muted">Posti liberi in Laboratorio</dt>
        <dd className="num">{`${data.slots_free} di ${CRITERIA.slots}`}</dd>
        <dt className="text-muted">Gabbia</dt>
        <dd className={cn(cage.up === false && "text-warn")}>{cageText}</dd>
        <dt className="text-muted">Lavori in coda</dt>
        <dd className="num">{cage.queued_jobs ?? "—"}</dd>
        <dt className="text-muted">Ultima notte</dt>
        <dd className="num">{day(cage.last_night)}</dd>
        <dt className="text-muted">Ultimo errore del codice</dt>
        <dd className="break-words">{cage.last_error ? `${cage.last_error.ref} · ${day(cage.last_error.day)}: ${cage.last_error.message ?? "errore sconosciuto"}` : "nessuno"}</dd>
      </dl>
      <div className="space-y-1">
        <h3 className="text-sm font-semibold">Ultime notti</h3>
        {data.nights.length === 0 ? (
          <p className="text-sm text-muted">Nessuna notte ancora</p>
        ) : (
          <ul aria-label="Ultime notti" className="space-y-1">
            {data.nights.map((n) => {
              const st = NIGHT[n.status] ?? { label: n.status, tone: "neutral" as StatusTone };
              return (
                <li key={`${n.day}-${n.ref}`} className="flex flex-wrap items-center gap-x-2 gap-y-0.5 border-t border-border py-1 text-sm first:border-t-0">
                  <span className="num text-muted">{day(n.day)}</span>
                  <span className="num font-semibold">{n.ref}</span>
                  <StatusBadge tone={st.tone}>{st.label}</StatusBadge>
                  {n.message && n.status !== "ok" && <span className="basis-full break-words text-xs text-muted">{n.message}</span>}
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </div>
  );
}

/** «Sperimentatore»: everything the Sperimentatore does, in one place; read only but the owner's yes for the real accounts. */
export default function Sperimentatore() {
  const { data, isError, isLoading } = useLabOverview();
  const by = (...statuses: string[]) => (data?.strategies ?? []).filter((s) => statuses.includes(s.status));
  const inTrial = by("in_prova", "respinta");
  const inLab = by("sperimentale");
  const promoted = by("new", "new_reale");
  const retired = by("ritirata");
  return (
    <div className="space-y-4">
      <PageHeader title="Sperimentatore" />
      <p className="text-sm text-muted">
        Le strategie che lo Sperimentatore scrive in codice e prova sullo storico; il CEO decide quali vanno nel portafoglio Laboratorio
        (al massimo {CRITERIA.slots}, {formatDecimal(String(CRITERIA.shareEur), 0)} € ciascuna) e quali promuovere. Sui conti reali serve sempre il tuo sì, con un importo massimo. Pagina in sola lettura, tranne quel sì e la soglia del consumo (solo amministratori).
      </p>
      {isError && <p className="text-loss">Impossibile leggere il Laboratorio</p>}
      {isLoading && <p className="text-sm text-muted">Caricamento…</p>}
      {data && (
        <>
          <LabGuardBox guard={data.guard} />
          <Section title="In prova" note="Scritte e provate di recente, senza una decisione del CEO; le respinte con il motivo.">
            <StrategyList items={inTrial} empty="Nessuna strategia in prova" label="Strategie in prova" />
            <RecentRuns runs={data.recent_runs} />
          </Section>
          <Section
            title="In Laboratorio"
            note={`Sperimentali approvate dal CEO: ognuna ha il suo portafoglio nascosto di 4.000 €, condotto da SMTrading sui segnali notturni con le regole delle prove sullo storico (gli agenti non vi operano). Per la promozione a «new»: almeno ${CRITERIA.days} giorni di borsa, ${CRITERIA.trades} operazioni chiuse, risultato netto sopra zero, perdita massima entro il ${CRITERIA.maxDrawdownPct}% e, per operazione, almeno metà del risultato della prova finale.`}
          >
            <StrategyList items={inLab} empty="Nessuna strategia in Laboratorio" withCriteria label="Strategie in Laboratorio" />
          </Section>
          <Section title="Promosse «new»" note="Usabili in tutti i portafogli di prova; sui conti reali solo dopo altri 20 giorni di borsa senza problemi, se il CEO li chiede e tu dici sì, fino all'importo che scrivi.">
            <StrategyList items={promoted} empty="Nessuna strategia promossa" withCriteria label="Strategie promosse" />
          </Section>
          <Section title="Ritirate">
            <StrategyList items={retired} empty="Nessuna strategia ritirata" label="Strategie ritirate" />
          </Section>
          <Section title="Prove nei portafogli nascosti" note="Un portafoglio per strategia in prova: si apre quando il CEO la approva come sperimentale, si chiude a fine prova (posizioni chiuse all'apertura successiva, poi archiviato). I criteri si misurano lì.">
            <Prove prove={data.prove} />
          </Section>
          <Section title="Vecchio Laboratorio condiviso" note="Sola lettura, per lo storico: dal 12/12 non prende nuove entrate; le posizioni rimaste le chiudono gli agenti.">
            <Laboratorio lab={data.laboratorio} />
          </Section>
          <Section title="Consumo e gabbia" note="La gabbia è il contenitore chiuso, senza rete, dove gira il codice: prove sullo storico e, ogni sera, i segnali.">
            <Consumption data={data} />
          </Section>
        </>
      )}
    </div>
  );
}
