/**
 * The panel «Adesso» at the top of «Elaborazioni GPU» (owner 09/12): what the GPU is doing right now (a classification
 * round, a nightly backfill batch, a podcast episode and its phase) or, idle, what comes next; the model's state; and
 * a notice when the model works on a request that is none of SMTrading's jobs (a test script, a manual request; asked
 * to llama-swap, cached a few seconds); «Stanotte», the backfill window with the archive's progress and a live feed of the latest classified news.
 * Below, «Regista della scheda» (`GpuRegista`): the GPU's queue of requests, the bench, the model switches.
 * Refreshed every 10 s while the tab is visible (`useGpuAdesso`), the countdowns every second.
 */
import { type ReactNode, useEffect, useState } from "react";
import { type GpuAdesso as Adesso, useGpuAdesso } from "@/api/hooks/gpu";
import { StatusBadge, type StatusTone } from "@/components/StatusBadge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { formatClock, formatDecimal } from "@/lib/format";
import { Regista } from "./GpuRegista";

const num = (n: number) => formatDecimal(String(n), 0);
const clock = (iso: string | null | undefined, now: Date) => (iso ? formatClock(iso, now) : "—");

const MODELLO: Record<Adesso["modello"]["stato"], { label: string; tone: StatusTone }> = {
  caricato: { label: "caricato", tone: "ok" },
  dormiente: { label: "a riposo", tone: "info" },
  irraggiungibile: { label: "non raggiungibile", tone: "danger" },
  spento: { label: "spento", tone: "neutral" },
  sconosciuto: { label: "non ancora controllato", tone: "neutral" },
};

/** the podcast's phases (the voice service reads and mixes in one call) */
const FASI = [
  { k: "fatti", label: "fatti" },
  { k: "testo", label: "testo" },
  { k: "voce", label: "voce e mix" },
  { k: "invio", label: "invio" },
];

function useNow(ms = 1000): Date {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const id = setInterval(() => {
      if (document.visibilityState !== "hidden") setNow(new Date());
    }, ms);
    return () => clearInterval(id);
  }, [ms]);
  return now;
}

/** "mm:ss" until `iso` (hours as "h:mm:ss"); null when already due */
export function countdown(iso: string, now: Date): string | null {
  const s = Math.floor((new Date(iso).getTime() - now.getTime()) / 1000);
  if (s <= 0) return null;
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = String(s % 60).padStart(2, "0");
  return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${r}` : `${m}:${r}`;
}

function Bar({ value, max, label }: { value: number; max: number; label: string }) {
  const pct = max > 0 ? Math.min(100, Math.round((value / max) * 100)) : 0;
  return (
    <div
      role="progressbar"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={max}
      aria-valuenow={value}
      className="h-2 w-full overflow-hidden rounded-full bg-border"
    >
      <div className="h-full rounded-full bg-accent transition-all" style={{ width: `${pct}%` }} />
    </div>
  );
}

function Row({ label, children, testId }: { label: string; children: ReactNode; testId?: string }) {
  return (
    <div className="flex flex-wrap justify-between gap-x-4 text-sm">
      <span className="text-muted">{label}</span>
      <span data-testid={testId} className="text-right">{children}</span>
    </div>
  );
}

function Lavoro({ l, now }: { l: Adesso["lavori"][number]; now: Date }) {
  const since = l.iniziato_at ? ` · dalle ${clock(l.iniziato_at, now)}` : "";
  if (l.lavoro === "podcast") {
    const at = FASI.findIndex((f) => f.k === l.fase);
    return (
      <div className="space-y-1" data-testid="adesso-podcast">
        <div className="text-sm font-medium">
          Podcast {l.edizione === "ita" ? "🇪🇺 Europa" : l.edizione === "usa" ? "🇺🇸 Wall Street" : ""} in preparazione{since}
        </div>
        <ol className="flex flex-wrap gap-1 text-xs">
          {FASI.map((f, i) => (
            <li key={f.k}>
              <StatusBadge tone={i < at ? "ok" : i === at ? "info" : "neutral"}>
                {i === at ? `▶ ${f.label}` : f.label}
              </StatusBadge>
            </li>
          ))}
          {l.fase === "salvataggio" && <li><StatusBadge tone="info">▶ salvataggio (senza invio)</StatusBadge></li>}
        </ol>
      </div>
    );
  }
  const what = l.lavoro === "giro"
    ? "Giro di classificazione delle notizie nuove"
    : l.lavoro === "ripasso"
      ? "Ripasso dell'archivio con il modello nuovo"
      : l.lavoro === "fonti_eu"
        ? "Traduzione delle fonti europee"
        : l.lavoro === "umore"
          ? "Umore dei social: lettura dei post"
          : l.lavoro === "documenti"
            ? `Lettura dei documenti societari${l.fase ? `: ${l.fase}` : ""}`
            : "Recupero notturno: un lotto di notizie passate";
  const fatti = l.fatti ?? 0;
  const totale = l.totale ?? 0;
  return (
    <div className="space-y-1" data-testid={`adesso-${l.lavoro}`}>
      <div className="flex flex-wrap justify-between gap-x-3 text-sm">
        <span className="font-medium">{what}</span>
        <span className="text-muted">{num(fatti)} di {num(totale)}{since}</span>
      </div>
      <Bar value={fatti} max={totale} label={what} />
    </div>
  );
}

/** the model busy with a request outside SMTrading's planned jobs */
function Fuori({ n }: { n: number | null }) {
  return (
    <div className="flex items-start gap-2 text-sm" data-testid="adesso-occupato">
      <span role="status" aria-label="modello al lavoro" className="relative mt-1.5 flex h-2.5 w-2.5 shrink-0">
        <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-accent opacity-75" />
        <span className="relative inline-flex h-2.5 w-2.5 rounded-full bg-accent" />
      </span>
      <span>
        <span className="font-medium">Il modello sta lavorando</span> — richiesta fuori dai lavori pianificati (prove o
        richieste manuali)
        {n != null && n > 0 && <span className="text-muted"> · {n === 1 ? "1 richiesta" : `${n} richieste`} in corso</span>}
      </span>
    </div>
  );
}

function Prossimi({ a, now }: { a: Adesso; now: Date }) {
  const p = a.prossimo;
  const unreachable = a.modello.stato === "irraggiungibile";
  const giro = p.giro_at ? countdown(p.giro_at, now) : null;
  return (
    <ul className="space-y-0.5 text-sm" data-testid="adesso-prossimi">
      <li>
        <span className="text-muted">Prossimo giro: </span>
        {!p.giro_at ? "classificazione spenta" : unreachable ? "quando il modello risponde" : giro ? `tra ${giro}` : "a momenti"}
      </li>
      <li>
        <span className="text-muted">Recupero notturno: </span>
        {a.stanotte.in_corso && a.stanotte.acceso
          ? `in corso fino alle ${clock(a.stanotte.alle, now)}`
          : p.recupero_at
            ? `dalle ${clock(p.recupero_at, now)} (tra ${countdown(p.recupero_at, now) ?? "poco"})`
            : "spento"}
      </li>
      <li>
        <span className="text-muted">Prossimo podcast: </span>
        {p.podcast ? `${p.podcast.bandiera} ${p.podcast.nome} alle ${clock(p.podcast.at, now)}` : "nessuno in programma"}
      </li>
    </ul>
  );
}

function Stanotte({ a, now }: { a: Adesso; now: Date }) {
  const s = a.stanotte;
  const pct = s.totale > 0 ? Math.round((s.fatte / s.totale) * 100) : 100;
  const badge: { label: string; tone: StatusTone } = !s.acceso
    ? { label: "spento", tone: "neutral" }
    : s.in_corso
      ? { label: "in corso", tone: "info" }
      : { label: `dalle ${clock(s.dalle, now)}`, tone: "neutral" };
  const fine = s.notti === 0
    ? "archivio completato"
    : s.fine_stimata
      ? `verso le ${clock(s.fine_stimata, now)}`
      : s.notti != null
        ? `ancora circa ${s.notti} notti`
        : "—";
  return (
    <div className="space-y-2" data-testid="adesso-stanotte">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-semibold">Stanotte: recupero {s.finestra}</h3>
        <StatusBadge tone={badge.tone}>{badge.label}</StatusBadge>
      </div>
      <Bar value={s.fatte} max={s.totale} label="Archivio classificato" />
      <Row label="Archivio classificato" testId="adesso-archivio">
        {num(s.fatte)} di {num(s.totale)} ({pct}%) · rimangono {num(s.da_fare)}
      </Row>
      <Row label={s.in_corso ? "Classificate stanotte" : "Ultima notte"} testId="adesso-notte">
        {num(s.classificate)} classificate, {num(s.errori)} errori
      </Row>
      <Row label="Ritmo">
        {s.per_minuto.toLocaleString("it-IT")} al minuto {s.misurato ? "(misurato stanotte)" : "(previsto)"}
      </Row>
      <Row label="Fine stimata" testId="adesso-fine">{fine}</Row>
      <Row label="Avvisi inviati oggi">{num(s.avvisi_oggi)}</Row>
      {s.ripasso && (s.ripasso.acceso || s.ripasso.rilette > 0) && (
        <Row label="Ripasso dell'archivio" testId="adesso-ripasso-notte">
          {num(s.ripasso.rilette)} rilette, {num(s.ripasso.errori)} errori · rimangono {num(s.ripasso.da_fare)}
        </Row>
      )}
    </div>
  );
}

function Feed({ a, now }: { a: Adesso; now: Date }) {
  return (
    <div className="space-y-1">
      <h3 className="text-sm font-semibold">
        Ultima ora: <span data-testid="adesso-ultima-ora">{num(a.ultima_ora.classificate)} classificate</span>
        {a.ultima_ora.errori > 0 ? `, ${num(a.ultima_ora.errori)} errori` : ""}
      </h3>
      {a.ultime.length === 0 ? (
        <p className="text-sm text-muted">Nessuna notizia classificata.</p>
      ) : (
        <ul data-testid="adesso-feed">
          {a.ultime.map((n) => (
            <li key={n.id} className="flex flex-wrap items-center gap-x-2 gap-y-0.5 border-b border-border py-1 text-sm last:border-0">
              <span className="text-xs text-muted">{clock(n.classificata, now)}</span>
              {n.simbolo && <span className="font-mono font-semibold">{n.simbolo}</span>}
              {n.esito === "errore"
                ? <StatusBadge tone="warn">errore</StatusBadge>
                : n.grave
                  ? <StatusBadge tone="danger">grave</StatusBadge>
                  : <StatusBadge tone="neutral">non grave</StatusBadge>}
              <span className="min-w-0 flex-1 basis-full break-words sm:basis-auto">{n.titolo}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function GpuAdesso() {
  const q = useGpuAdesso();
  const now = useNow();
  const a = q.data;
  return (
    <Card data-testid="gpu-adesso">
      <CardHeader><CardTitle>Adesso</CardTitle></CardHeader>
      <CardContent className="space-y-4">
        {q.isLoading && <p className="text-sm text-muted">Caricamento…</p>}
        {q.error && !a && <p className="text-sm text-loss">Stato non leggibile: {(q.error as Error).message}</p>}
        {a && (
          <>
            <div className="grid gap-4 md:grid-cols-2">
              <div className="space-y-2">
                <h3 className="text-sm font-semibold">In corso</h3>
                {a.lavori.length === 0 && a.modello.occupato ? (
                  <Fuori n={a.modello.richieste_in_corso} />
                ) : a.lavori.length === 0 ? (
                  <p className="text-sm" data-testid="adesso-attesa">
                    <StatusBadge tone="neutral">in attesa</StatusBadge>
                  </p>
                ) : (
                  a.lavori.map((l) => <Lavoro key={l.lavoro} l={l} now={now} />)
                )}
                <Prossimi a={a} now={now} />
              </div>
              <div className="space-y-1">
                <h3 className="text-sm font-semibold">Modello</h3>
                <Row label="Stato" testId="adesso-modello">
                  <StatusBadge tone={MODELLO[a.modello.stato].tone}>{MODELLO[a.modello.stato].label}</StatusBadge>
                  {a.modello.stato === "irraggiungibile" && a.modello.irraggiungibile_da
                    ? ` dalle ${clock(a.modello.irraggiungibile_da, now)}`
                    : ""}
                </Row>
                <Row label="Controllato">{clock(a.modello.controllato_at, now)}</Row>
                <Row label="Ultima risposta">{clock(a.modello.ultima_risposta, now)}</Row>
                <Row label="Secondi per notizia">
                  {a.modello.secondi_medi == null ? "—" : a.modello.secondi_medi.toLocaleString("it-IT")}
                </Row>
              </div>
            </div>
            <div className="grid gap-4 md:grid-cols-2">
              <Stanotte a={a} now={now} />
              <Feed a={a} now={now} />
            </div>
            {a.regista && <Regista r={a.regista} />}
          </>
        )}
      </CardContent>
    </Card>
  );
}
