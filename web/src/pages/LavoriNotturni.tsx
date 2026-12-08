import type { ReactNode } from "react";
import { useLavoriNotturni } from "@/api/hooks/lavoriNotturni";
import type { LavoriNotturni as Data, NightJob, NightLimit, NightOutcome, NightPortfolio, NightStrategyGroup } from "@/api/types";
import { PageHeader } from "@/components/PageHeader";
import { StatusBadge, type StatusTone } from "@/components/StatusBadge";
import { Card, CardContent } from "@/components/ui/card";
import { formatClock, formatDateTime, formatHolding } from "@/lib/format";
import { barStyle, pct } from "@/lib/nightTimeline";
import { cn } from "@/lib/utils";

const OUTCOME: Record<NightOutcome, { label: string; tone: StatusTone; bar: string }> = {
  ok: { label: "ok", tone: "ok", bar: "bg-gain" },
  in_corso: { label: "in corso", tone: "info", bar: "bg-accent" },
  in_attesa: { label: "in attesa", tone: "neutral", bar: "bg-muted" },
  saltato: { label: "saltato", tone: "warn", bar: "bg-warn" },
  errore: { label: "errore", tone: "danger", bar: "bg-loss" },
  non_previsto: { label: "non previsto", tone: "neutral", bar: "bg-muted" },
  nessuna_traccia: { label: "nessuna traccia", tone: "neutral", bar: "bg-muted" },
};

/** The hours of the night, 22:00 → 08:00 (9 or 11 hours on the nights the clocks change). */
function hourTicks(night: Data["notte"]): { label: string; left: string }[] {
  const start = Date.parse(night.inizio);
  const span = Date.parse(night.fine) - start;
  const out = [];
  for (let t = start; t <= start + span; t += 3_600_000) {
    out.push({ label: formatClock(new Date(t).toISOString(), new Date(t)), left: pct(((t - start) / span) * 100) });
  }
  return out;
}

function who(j: NightJob): string {
  return j.chi === "agente" && j.agente ? `agente · ${j.agente}` : j.chi;
}

function Outcome({ job }: { job: NightJob }) {
  const o = OUTCOME[job.esito];
  return <StatusBadge tone={o.tone}>{o.label}</StatusBadge>;
}

function Timeline({ data }: { data: Data }) {
  const planned = data.lavori.filter((j) => !j.continuo && j.previsto.length > 0);
  const always = data.lavori.filter((j) => j.continuo);
  const ticks = hourTicks(data.notte);
  const now = data.notte.in_corso ? barStyle(data.notte, data.ora, data.ora) : null;
  return (
    <Card>
      <CardContent className="space-y-3 pt-6">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h2 className="text-base font-semibold">La notte</h2>
          <p className="text-xs text-muted">
            {formatDateTime(data.notte.inizio).slice(0, 16)} → {formatDateTime(data.notte.fine).slice(0, 16)}
            {data.notte.in_corso ? " · in corso" : ""} · barra chiara: orario previsto, barra piena: com'è andata
          </p>
        </div>
        <div className="overflow-x-auto">
          <div className="min-w-[640px]">
            <div className="relative ml-56 h-5 text-[11px] text-muted" aria-hidden>
              {ticks.map((t) => (
                <span key={t.left} className="absolute -translate-x-1/2" style={{ left: t.left }}>
                  {t.label}
                </span>
              ))}
            </div>
            <ul aria-label="Linea del tempo della notte" className="space-y-1">
              {planned.map((j) => (
                <li key={j.id} className="flex items-center gap-2">
                  <span data-testid="bar-label" className="shrink-0 truncate text-xs" style={{ width: "13.5rem" }} title={`${j.nome} · ${j.orario}`}>
                    {j.nome}
                  </span>
                  <div className="relative h-5 flex-1 rounded bg-border/30">
                    {ticks.map((t) => (
                      <span key={t.left} className="absolute inset-y-0 w-px bg-border/60" style={{ left: t.left }} aria-hidden />
                    ))}
                    {j.previsto.map((p) => {
                      const s = barStyle(data.notte, p.inizio, p.fine);
                      return s ? (
                        <span
                          key={p.inizio}
                          data-testid="bar-planned"
                          className="absolute inset-y-0.5 rounded border border-dashed border-muted/70 bg-muted/15"
                          style={s}
                          title={`previsto ${formatClock(p.inizio, new Date(p.inizio))}–${formatClock(p.fine, new Date(p.fine))}`}
                        />
                      ) : null;
                    })}
                    {j.inizio && (() => {
                      const s = barStyle(data.notte, j.inizio, j.fine ?? (data.notte.in_corso ? data.ora : j.inizio));
                      return s ? (
                        <span
                          data-testid="bar-actual"
                          className={cn("absolute inset-y-1 rounded", OUTCOME[j.esito].bar)}
                          style={s}
                          title={`${OUTCOME[j.esito].label}${j.motivo ? `: ${j.motivo}` : ""} · ${formatClock(j.inizio, new Date(j.inizio))}${j.fine ? `–${formatClock(j.fine, new Date(j.fine))}` : ""}`}
                        />
                      ) : null;
                    })()}
                    {now && <span className="absolute inset-y-0 w-0.5 bg-accent" style={{ left: now.left }} aria-hidden title="adesso" />}
                  </div>
                </li>
              ))}
            </ul>
          </div>
        </div>
        {always.length > 0 && (
          <p className="text-xs text-muted">
            Sempre attivi, tutta la notte: {always.map((j) => j.nome).join(" · ")}
          </p>
        )}
      </CardContent>
    </Card>
  );
}

function JobsTable({ data }: { data: Data }) {
  return (
    <Card>
      <CardContent className="pt-6">
        <h2 className="mb-3 text-base font-semibold">Lavori</h2>
        <div className="overflow-x-auto">
          <table aria-label="Lavori della notte" className="w-full text-sm">
            <thead>
              <tr className="border-b border-border text-left text-xs text-muted">
                <th className="py-2 pr-3 font-medium">Lavoro</th>
                <th className="py-2 pr-3 font-medium">Chi</th>
                <th className="py-2 pr-3 font-medium">Quando</th>
                <th className="py-2 pr-3 font-medium">Stanotte</th>
                <th className="py-2 pr-3 font-medium">Durata</th>
                <th className="py-2 pr-3 font-medium">Quantità</th>
                <th className="py-2 font-medium">Prossimo avvio</th>
              </tr>
            </thead>
            <tbody>
              {data.lavori.map((j) => (
                <tr key={j.id} className="border-b border-border/60 align-top last:border-0">
                  <td className="py-2 pr-3">
                    <span className="block font-medium" title={`Traccia: ${j.traccia}`}>{j.nome}</span>
                    <span className="block text-xs text-muted">{j.cosa}</span>
                  </td>
                  <td className="whitespace-nowrap py-2 pr-3 text-xs">{who(j)}</td>
                  <td className="py-2 pr-3 text-xs">{j.orario}</td>
                  <td className="py-2 pr-3">
                    <Outcome job={j} />
                    {j.motivo && <span className="mt-0.5 block max-w-xs text-xs text-muted">{j.motivo}</span>}
                  </td>
                  <td className="whitespace-nowrap py-2 pr-3 text-xs num">{j.durata_s != null ? formatHolding(j.durata_s) : "—"}</td>
                  <td className="py-2 pr-3 text-xs">{j.quantita ?? "—"}</td>
                  <td className="whitespace-nowrap py-2 text-xs num">
                    {j.continuo ? "sempre" : j.prossimo_avvio ? formatClock(j.prossimo_avvio, new Date(data.ora)) : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {data.paperclip.errore && (
          <p className="mt-2 text-xs text-warn">Cicli degli agenti: {data.paperclip.errore}</p>
        )}
        {data.paperclip.letto_alle && (
          <p className="mt-2 text-xs text-muted">Cicli degli agenti letti da Paperclip alle {formatClock(data.paperclip.letto_alle, new Date(data.ora))}.</p>
        )}
      </CardContent>
    </Card>
  );
}

function Limits({ items, label }: { items: NightLimit[]; label: string }) {
  return (
    <dl aria-label={label} className="grid gap-x-4 gap-y-1 sm:grid-cols-2">
      {items.map((l) => (
        <div key={l.nome} className="flex flex-col sm:flex-row sm:gap-2">
          <dt className="shrink-0 text-xs text-muted sm:w-44">{l.nome}</dt>
          <dd className="text-xs">{l.valore}</dd>
        </div>
      ))}
    </dl>
  );
}

function PortfolioBox({ p }: { p: NightPortfolio }) {
  return (
    <div className="rounded-md border border-border/70 p-3">
      <p className="mb-2 text-sm">
        <span className="font-medium">{p.nome}</span>
        {p.codice && <span className="text-muted"> · {p.codice}</span>}
        <span className="text-xs text-muted"> · {p.conto} · {p.stato}</span>
        {p.originale && <span className="text-xs text-muted"> · gemello di {p.originale}</span>}
      </p>
      <Limits items={p.limiti} label={`Limiti di ${p.nome}`} />
      {p.freni && (
        <div className="mt-2">
          <p className="text-xs font-medium">Freni del portafoglio</p>
          <Limits items={p.freni} label={`Freni di ${p.nome}`} />
        </div>
      )}
    </div>
  );
}

function Group({ g }: { g: NightStrategyGroup }) {
  return (
    <Card>
      <CardContent className="space-y-3 pt-6">
        <div>
          <h3 className="text-sm font-semibold">{g.nome}</h3>
          <p className="text-xs text-muted">{g.quando}</p>
        </div>
        <ul className="list-disc space-y-0.5 pl-5 text-xs">
          {g.regole.map((r) => (
            <li key={r}>{r}</li>
          ))}
        </ul>
        {g.vuoto && <p className="text-sm text-muted">{g.vuoto}</p>}
        {g.voci.length > 0 && (
          <ul className="space-y-1.5">
            {g.voci.map((v) => (
              <li key={v.nome} className="rounded-md border border-border/70 p-2 text-sm">
                <span className="font-medium">{v.nome}</span>
                <span className="text-xs text-muted"> · {v.stato}</span>
                {v.simboli != null && <span className="text-xs text-muted"> · {v.simboli} simboli</span>}
                {v.crypto && <span className="text-xs text-accent"> · <span>crypto: anche sab-dom</span></span>}
                {v.dettaglio && <span className="block text-xs text-muted">{v.dettaglio}</span>}
                {v.limiti && <div className="mt-1"><Limits items={v.limiti} label={`Freni di ${v.nome}`} /></div>}
              </li>
            ))}
          </ul>
        )}
        {g.portafogli.length > 0 && (
          <div className="grid gap-2 lg:grid-cols-2">
            {g.portafogli.map((p) => (
              <PortfolioBox key={p.id} p={p} />
            ))}
          </div>
        )}
      </CardContent>
    </Card>
  );
}

function Strategies({ data }: { data: Data }) {
  const g = data.strategie.globali;
  const brakes: ReactNode[] = [
    <li key="ks">Kill-switch: {g.kill_switch ? "ACCESO, passano solo gli ordini che riducono" : "spento"}</li>,
    <li key="gl">Blocco aperture globale: {g.blocco_globale ? `${g.blocco_globale.motivo} (da ${g.blocco_globale.da})` : "nessuno"}</li>,
    ...g.blocchi_portafoglio.map((b) => (
      <li key={`b-${b.portafoglio}`}>Blocco aperture · {b.portafoglio}: {b.motivo}</li>
    )),
    ...g.solo_chiusure.map((r) => (
      <li key={`r-${r.portafoglio}`}>Solo chiusure · {r.portafoglio}{r.motivo ? `: ${r.motivo}` : ""}{r.fino ? ` fino a ${formatClock(r.fino, new Date(data.ora))}` : ""}</li>
    )),
    <li key="tg">Telegram in silenzio {g.silenzio_telegram}: i messaggi non urgenti aspettano il mattino</li>,
  ];
  return (
    <section aria-label="Strategie notturne" className="space-y-3">
      <h2 className="text-base font-semibold">Strategie notturne</h2>
      <p className="text-xs text-muted">Quello che può operare di notte e i limiti che SMTrading applica, come sono impostati (sola lettura).</p>
      <Card>
        <CardContent className="pt-6">
          <h3 className="mb-1 text-sm font-semibold">Freni di tutto il sistema</h3>
          <ul className="list-disc space-y-0.5 pl-5 text-xs">{brakes}</ul>
        </CardContent>
      </Card>
      {data.strategie.gruppi.map((group) => (
        <Group key={group.tipo} g={group} />
      ))}
    </section>
  );
}

export default function LavoriNotturni() {
  const { data, isLoading, error } = useLavoriNotturni();
  return (
    <div className="space-y-4">
      <PageHeader title="Lavori notturni" />
      {isLoading && <p className="text-sm text-muted">Caricamento…</p>}
      {error && <p className="text-sm text-loss">Lavori notturni non leggibili: {(error as Error).message}</p>}
      {data && (
        <>
          <Timeline data={data} />
          <JobsTable data={data} />
          <Strategies data={data} />
        </>
      )}
    </div>
  );
}
