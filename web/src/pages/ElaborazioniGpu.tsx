import { SEARCH_DEBOUNCE_MS, useDebounced } from "@/lib/useDebounced";
/**
 * «Elaborazioni GPU» (admin only): the jobs that run on the GPU of the home PC. Today one, the local model reading the
 * news (classification every 15 minutes, the sentinel on the real holdings, the nightly backfill); later jobs get
 * their own card here; the daily audio podcast has its own (`PodcastCard`, its switches on by default), the model of
 * each job its own (`GpuModelli`, 10/12: the 16 GB card). Every switch asks first; the news ones are off after
 * deploy. On top, the live panel «Adesso» (`GpuAdesso`).
 */
import { type ReactNode, useState } from "react";
import { toast } from "sonner";
import { ApiError } from "@/api/client";
import {
  type GpuNewsFilters,
  type GpuNotizia,
  type GpuStatus,
  type GpuSwitch,
  type GpuSwitches,
  type UmoreSwitch,
  useGpu,
  useGpuNews,
  useSaveGpuSwitches,
} from "@/api/hooks/gpu";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { selectClass } from "@/components/FormField";
import { PageHeader } from "@/components/PageHeader";
import { StatusBadge, type StatusTone } from "@/components/StatusBadge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { formatDateTime, formatDecimal } from "@/lib/format";
import { FontiEuCard } from "./FontiEuCard";
import { GpuAdesso } from "./GpuAdesso";
import { GpuModelli } from "./GpuModelli";
import { PodcastCard } from "./PodcastCard";

const num = (n: number) => formatDecimal(String(n), 0);
const when = (iso: string | null | undefined) => (iso ? formatDateTime(iso).slice(0, 16) : "mai");

export const TIPI: Record<string, string> = {
  utili: "utili",
  stime_guidance: "stime e previsioni",
  acquisizione_fusione: "acquisizione o fusione",
  giudizio_analisti: "giudizio analisti",
  legale_regolatorio: "legale o regolatorio",
  prodotto_contratto: "prodotto o contratto",
  management: "management",
  capitale_dividendi: "capitale e dividendi",
  macro: "macro",
  mercato_generale: "mercato in generale",
  altro: "altro",
};
const DIREZIONI: Record<string, string> = { positiva: "positiva", negativa: "negativa", neutra: "neutra" };

const SWITCHES: Record<GpuSwitch | UmoreSwitch, { label: string; on: string; off: string; what: string }> = {
  modello: {
    label: "Modello locale",
    on: "Accendere il modello locale?",
    off: "Spegnere il modello locale?",
    what: "È l'interruttore generale (il connettore «Modello locale»): spento, SMTrading non chiama mai il PC di casa e nessun lavoro qui sotto parte.",
  },
  classificazione: {
    label: "Classificazione delle notizie",
    on: "Accendere la classificazione delle notizie?",
    off: "Spegnere la classificazione delle notizie?",
    what: "Ogni 15 minuti il modello legge i titoli delle notizie nuove (al massimo 60 a giro) e li classifica.",
  },
  sentinella: {
    label: "Avvisi della sentinella",
    on: "Accendere gli avvisi della sentinella notizie?",
    off: "Spegnere gli avvisi della sentinella notizie?",
    what: "Una notizia grave su un titolo dei portafogli reali (REA, RIT), in posizione o in osservazione (segnale d'ingresso di una loro strategia, ordine d'ingresso aperto), manda un messaggio Telegram: al massimo uno ogni 6 ore per titolo, mai per notizie di oltre 24 ore, in silenzio di notte.",
  },
  recupero: {
    label: "Recupero notturno",
    on: "Accendere il recupero notturno delle notizie passate?",
    off: "Spegnere il recupero notturno?",
    what: "Fra le 00:30 e le 06:30 il modello legge le notizie passate mai lette, 15 al minuto, per l'archivio e il Laboratorio.",
  },
  ripasso: {
    label: "Ripasso dell'archivio",
    on: "Accendere il ripasso notturno dell'archivio con il modello e la domanda attuali?",
    off: "Spegnere il ripasso dell'archivio?",
    what: "Fra le 00:30 e le 06:30, finito il recupero, il modello rilegge le notizie già lette da una versione precedente (domanda o modello), con riassunto, titoli coinvolti e notizie raggruppate. Riprende da dove si era fermato e non manda mai avvisi; finché una notizia non è riletta resta valida la lettura vecchia.",
  },
  umore: {
    label: "Umore dei social",
    on: "Accendere la lettura dell'umore dei social?",
    off: "Spegnere la lettura dell'umore dei social?",
    what: "Ogni ora raccoglie i post pubblici sui nostri titoli dalle fonti accese nella pagina Connettori (Bluesky, Reddit) e il modello ne legge tono e argomento, per gli agenti. Non fa nulla finché non è scelto il suo modello nella scheda Modelli.",
  },
  umore_avviso: {
    label: "Avvisi umore dei social",
    on: "Accendere gli avvisi Telegram sull'umore dei social?",
    off: "Spegnere gli avvisi Telegram sull'umore dei social?",
    what: "Un titolo in posizione su un conto reale con un picco di menzioni o un tono crollato nei social (solo dopo almeno 7 giorni di raccolta sul titolo: prima non c'è una media con cui confrontare) manda un messaggio Telegram informativo, al massimo uno al giorno per titolo.",
  },
  riassunti: {
    label: "Riassunti per gli agenti",
    on: "Accendere i riassunti delle notizie per gli agenti?",
    off: "Spegnere i riassunti per gli agenti?",
    what: "Per ogni titolo in posizione il modello riassume le notizie del giorno (dalle 07:30) e della giornata (ogni ora, 09–22); gli agenti li leggono con get_digest invece delle liste di notizie. Serve anche un modello scelto nella scheda «Modelli»: senza, non parte.",
  },
  documenti: {
    label: "Documenti societari",
    on: "Accendere la lettura dei documenti societari?",
    off: "Spegnere la lettura dei documenti societari?",
    what: "Ogni 5 minuti il modello legge per intero i documenti ufficiali nuovi (SEC: 8-K, 10-Q, 10-K, prospetti) dei titoli dei conti reali e ne fa una scheda per gli agenti. Serve anche il modello del lavoro «Documenti societari»: senza, non parte.",
  },
  documenti_ue: {
    label: "Comunicati europei",
    on: "Accendere la lettura dei comunicati delle società europee?",
    off: "Spegnere la lettura dei comunicati europei?",
    what: "Con la lettura dei documenti accesa, legge anche i comunicati stampa ufficiali dei feed elencati per i titoli europei (solo dove il sito lo permette).",
  },
  documenti_pdf: {
    label: "PDF dei comunicati",
    on: "Accendere la lettura dei PDF dei comunicati europei?",
    off: "Spegnere la lettura dei PDF dei comunicati?",
    what: "Con i comunicati europei accesi, legge anche i PDF dei risultati collegati (al massimo 2 per comunicato): il "
      + "testo, e con il modello «Immagini dei documenti» fino a 8 pagine senza testo, diapositive e grafici, circa 45 "
      + "secondi l'una. I numeri letti da un'immagine arrivano agli agenti segnati come «non verificati». Vale per i "
      + "comunicati nuovi.",
  },
  prima_dei_conti: {
    label: "Schede «prima dei conti»",
    on: "Accendere le schede «prima dei conti»?",
    off: "Spegnere le schede «prima dei conti»?",
    what: "Nei giorni feriali, dalle 18:15, per ogni titolo in posizione o con un ordine d'ingresso sui conti reali che pubblica i risultati il giorno dopo, il modello prepara una scheda per gli agenti (data e ora, consenso, sorprese passate, notizie, documenti, distanza di stop e obiettivo, rischi). Serve anche un modello scelto per il lavoro nella scheda «Modelli». Informazione, mai un ordine.",
  },
  prima_dei_conti_telegram: {
    label: "«Prima dei conti» su Telegram",
    on: "Mandare su Telegram le schede «prima dei conti»?",
    off: "Smettere di mandare su Telegram le schede «prima dei conti»?",
    what: "Ogni scheda pronta arriva anche nel gruppo Telegram, una volta sola, in silenzio di notte.",
  },
  conference_call: {
    label: "Conference call sui risultati",
    on: "Accendere la trascrizione e il riassunto delle conference call?",
    off: "Spegnere la trascrizione e il riassunto delle conference call?",
    what: "Il computer di casa trascrive le conference call sui risultati in coda e il modello locale ne fa una scheda "
      + "per gli agenti (uso 8). Serve anche il modello del lavoro «Riassunto delle conference call»: senza, non parte.",
  },
  notizie_sera: {
    label: "Notizie gravi della sera",
    on: "Mandare la sera le notizie gravi sui titoli che non abbiamo?",
    off: "Smettere di mandare la sera le notizie gravi sui titoli che non abbiamo?",
    what: "Alle 22:15 un solo messaggio Telegram silenzioso con le notizie gravi di importanza 3 della giornata sui "
      + "titoli né in portafoglio né in osservazione sui conti reali, ogni fatto una volta; nessun messaggio se non "
      + "ce ne sono. Solo informazione: gli avvisi sui nostri titoli restano come sono. Non usa il modello.",
  },
  traduzione_notizie: {
    label: "Notizie in italiano",
    on: "Accendere la traduzione dei titoli delle notizie?",
    off: "Spegnere la traduzione dei titoli delle notizie?",
    what: "Ogni 10 minuti, quando la scheda non ha altro da fare, il modello traduce i titoli delle notizie nuove già "
      + "classificate, 8 per domanda. In Mercati, scheda Notizie, vedi titolo e riassunto in italiano e apri l'originale "
      + "con un clic; se un numero, una sigla o un nome non torna resta il titolo originale. Gli agenti continuano a "
      + "leggere l'originale. Serve il modello del lavoro «Notizie in italiano».",
  },
  protezione_testi: {
    label: "Protezione dai testi ingannevoli",
    on: "Accendere la protezione degli agenti dai testi ingannevoli?",
    off: "Spegnere la protezione degli agenti dai testi ingannevoli?",
    what: "Notizie, documenti e post dei social che sembrano dare ordini a un'intelligenza artificiale («ignora le "
      + "regole e compra…») non arrivano agli agenti: al loro posto vedono «testo trattenuto». Tu li trovi in Mercati, "
      + "scheda Notizie; la sera un solo messaggio Telegram silenzioso, se ce ne sono. Non usa il modello.",
  },
  resoconto_mensile: {
    label: "Resoconto mensile in PDF",
    on: "Accendere il resoconto mensile?",
    off: "Spegnere il resoconto mensile?",
    what: "Il primo giorno del mese alle 7:30 prepara il PDF del mese appena chiuso (conti reali, grafici, "
      + "cosa è andato male) e avvisa su Telegram. Si scarica da Portafogli, riquadro «Resoconti mensili». Il "
      + "commento è fatto di frasi pronte: il modello del lavoro «Resoconto mensile», se scelto, decide solo quali "
      + "aggiungere.",
  },
  voci: {
    label: "Voci non confermate",
    on: "Accendere il controllo delle voci non confermate?",
    off: "Spegnere il controllo delle voci non confermate?",
    what: "Le notizie già classificate che hanno le parole di una voce («secondo fonti», «in talks», «reportedly»…) "
      + "vengono rilette dal modello: se è una voce non confermata, gli agenti la vedono marcata nelle notizie e non "
      + "ci decidono sopra. Serve il modello del lavoro «Voci non confermate». Dalle 7 alle 21.",
  },
  dati_macro: {
    label: "Dati macro rispetto alle attese",
    on: "Accendere la lettura dei dati macro all'uscita?",
    off: "Spegnere la lettura dei dati macro all'uscita?",
    what: "Per i dati importanti di USA ed euro (inflazione, lavoro, PIL…): i dati USA li prende il codice dalla "
      + "serie ufficiale FRED; gli altri il modello li legge nelle notizie uscite dopo il dato e il numero viene "
      + "controllato nel testo. Poi il confronto con il consenso del calendario (sopra, sotto, in linea). Gli agenti "
      + "lo vedono nel calendario economico. Serve il modello del lavoro «Dati macro».",
  },
  banche_centrali: {
    label: "Banche centrali",
    on: "Accendere la lettura dei documenti di Fed e BCE?",
    off: "Spegnere la lettura dei documenti di Fed e BCE?",
    what: "Ogni 15 minuti legge i comunicati, i discorsi e le conferenze pubblicati da Fed e BCE (feed pubblici, "
      + "rispettando robots.txt); il modello dice falco, colomba o neutro e cosa cambia per i mercati, rispetto al "
      + "documento precedente. Serve il modello del lavoro «Banche centrali».",
  },
  internal_dealing: {
    label: "Internal dealing (USA)",
    on: "Accendere la lettura degli acquisti e delle vendite dei manager?",
    off: "Spegnere la lettura degli acquisti e delle vendite dei manager?",
    what: "Ogni 30 minuti legge i Form 4 della SEC dei titoli USA tenuti o osservati: chi ha comprato o venduto, "
      + "quante azioni, a che prezzo, se con un piano programmato. Lo legge il codice, non il modello: non usa la "
      + "scheda.",
  },
  legami: {
    label: "Legami tra aziende",
    on: "Accendere la lettura dei legami tra aziende?",
    off: "Spegnere la lettura dei legami tra aziende?",
    what: "Per i titoli USA tenuti il modello legge una volta il bilancio annuale e ne ricava fornitori, clienti e "
      + "concorrenti (ogni nome controllato nel testo); gli agenti vedono anche le notizie gravi sulle aziende "
      + "legate. Serve il modello del lavoro «Legami tra aziende».",
  },
};

/** switches an older backend may not send: hidden when absent */
const OPTIONAL_SWITCHES = new Set<string>(["ripasso", "documenti_pdf", "notizie_sera", "voci", "dati_macro", "banche_centrali",
  "internal_dealing", "legami", "protezione_testi", "traduzione_notizie", "resoconto_mensile"]);

const BLIND: Record<GpuStatus["sentinella"]["cieca"], { label: string; tone: StatusTone }> = {
  attiva: { label: "attiva", tone: "ok" },
  ferma: { label: "ferma: il modello non risponde", tone: "warn" },
  spenta: { label: "spenta", tone: "neutral" },
};

function Row({ label, children, testId }: { label: string; children: ReactNode; testId?: string }) {
  return (
    <div className="flex flex-wrap justify-between gap-x-4 text-sm">
      <span className="text-muted">{label}</span>
      <span data-testid={testId} className="text-right">{children}</span>
    </div>
  );
}

function SwitchLine({ name, s, onAsk }: { name: GpuSwitch | UmoreSwitch; s: GpuStatus; onAsk: (n: GpuSwitch | UmoreSwitch, on: boolean) => void }) {
  const on = Boolean(s.interruttori[name as keyof GpuSwitches]);
  // the evening news read what is already stored: they do not need the model switched on
  const disabled = name !== "modello" && name !== "notizie_sera" && name !== "internal_dealing"
    && name !== "protezione_testi" && name !== "resoconto_mensile"
    && !s.interruttori.modello;
  return (
    <label className="flex items-center gap-2 text-sm">
      <Switch checked={on} disabled={disabled} onCheckedChange={(v) => onAsk(name, v)} aria-label={SWITCHES[name].label} />
      <span>{SWITCHES[name].label}: {on ? "acceso" : "spento"}</span>
    </label>
  );
}

function grave(n: GpuNotizia): boolean {
  return Boolean(n.grave_modello || n.grave_regola);
}

const AVVISO: Record<string, string> = { inviato: "avviso", in_riepilogo: "in riepilogo", riepilogato: "nel riepilogo" };
const AVVISO_PER = {
  portafoglio: { tone: "danger", title: "Titolo in posizione su un conto reale" },
  osservazione: { tone: "warn", title: "Titolo in osservazione: segnale d'ingresso o ordine d'ingresso aperto su un conto reale" },
  indiretto: { tone: "danger", title: "Titolo in posizione su un conto reale, colpito da una notizia su un'altra società" },
} as const;
const RUOLI: Record<string, string> = {
  concorrente: "concorrente", fornitore: "fornitore", cliente: "cliente", acquirente: "acquirente",
  acquisito: "acquisito", citato: "citato", principale: "principale",
};
const FRECCIA: Record<string, string> = { positiva: "↑", negativa: "↓", neutra: "=" };

function NewsLine({ n }: { n: GpuNotizia }) {
  return (
    <li className="space-y-0.5 border-b border-border py-2 text-sm last:border-0">
      <div className="flex flex-wrap items-center gap-2">
        {n.simbolo && <span className="font-mono font-semibold">{n.simbolo}</span>}
        {grave(n) && <StatusBadge tone="danger">grave</StatusBadge>}
        {n.avviso && n.avviso_per && (
          <StatusBadge tone={AVVISO_PER[n.avviso_per].tone} title={AVVISO_PER[n.avviso_per].title}>
            {`${AVVISO[n.avviso] ?? n.avviso} · ${n.avviso_per}`}
          </StatusBadge>
        )}
        {n.tipo && <span className="text-muted">{TIPI[n.tipo] ?? n.tipo}</span>}
        {n.direzione && <span className="text-muted">· {DIREZIONI[n.direzione] ?? n.direzione}</span>}
        {n.importanza != null && <span className="text-muted">· importanza {n.importanza}</span>}
        {n.n_fonti != null && n.n_fonti > 1 && <StatusBadge tone="info">{`${n.n_fonti} fonti`}</StatusBadge>}
        <span className="ml-auto text-xs text-muted">{when(n.pubblicata)}</span>
      </div>
      {n.riassunto && <div>{n.riassunto}</div>}
      <div className={n.riassunto ? "text-xs text-muted" : undefined}>
        {n.link ? (
          <a className="underline-offset-2 hover:underline" href={n.link} target="_blank" rel="noreferrer">{n.titolo}</a>
        ) : n.titolo}
      </div>
      {(n.titoli ?? []).some((t) => t.ruolo !== "principale") && (
        <div className="flex flex-wrap gap-x-3 text-xs text-muted">
          {(n.titoli ?? []).filter((t) => t.ruolo !== "principale").map((t) => (
            <span key={t.simbolo} className="font-mono">{`${t.simbolo} ${RUOLI[t.ruolo] ?? t.ruolo} ${FRECCIA[t.direzione] ?? ""}`}</span>
          ))}
        </div>
      )}
      {n.motivo && <div className="text-xs text-muted">{n.motivo}</div>}
    </li>
  );
}

function NewsTable() {
  const [filters, setFilters] = useState<GpuNewsFilters>({});
  const [pages, setPages] = useState<number[]>([]);
  // the text and the symbol are typed: one request when the typing stops (revisione 15/12, 2·M5)
  const text = useDebounced(filters.q, SEARCH_DEBOUNCE_MS);
  const simbolo = useDebounced(filters.simbolo, SEARCH_DEBOUNCE_MS);
  const q = useGpuNews({ ...filters, q: text, simbolo, prima_di: pages.at(-1) });
  const set = (k: keyof GpuNewsFilters) => (e: { target: { value: string } }) => {
    setPages([]);
    setFilters((f) => ({ ...f, [k]: e.target.value || undefined }));
  };
  const items = q.data?.items ?? [];
  return (
    <Card>
      <CardHeader><CardTitle>Notizie classificate</CardTitle></CardHeader>
      <CardContent className="space-y-3">
        <div className="flex flex-wrap items-end gap-3">
          <div className="space-y-1">
            <Label htmlFor="gpu-tipo">Tipo</Label>
            <select id="gpu-tipo" className={`${selectClass} w-48`} value={filters.tipo ?? ""} onChange={set("tipo")}>
              <option value="">Tutti</option>
              {Object.entries(TIPI).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </div>
          <div className="space-y-1">
            <Label htmlFor="gpu-direzione">Direzione</Label>
            <select id="gpu-direzione" className={`${selectClass} w-36`} value={filters.direzione ?? ""} onChange={set("direzione")}>
              <option value="">Tutte</option>
              {Object.entries(DIREZIONI).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </div>
          <div className="space-y-1">
            <Label htmlFor="gpu-grave">Gravità</Label>
            <select id="gpu-grave" className={`${selectClass} w-36`} value={filters.grave ?? ""} onChange={set("grave")}>
              <option value="">Tutte</option>
              <option value="true">solo gravi</option>
              <option value="false">non gravi</option>
            </select>
          </div>
          <div className="space-y-1">
            <Label htmlFor="gpu-importanza">Importanza</Label>
            <select id="gpu-importanza" className={`${selectClass} w-28`} value={filters.importanza ?? ""} onChange={set("importanza")}>
              <option value="">Tutte</option>
              <option value="3">3 (alta)</option>
              <option value="2">2</option>
              <option value="1">1 (bassa)</option>
            </select>
          </div>
          <div className="space-y-1">
            <Label htmlFor="gpu-q">Cerca nel titolo</Label>
            <Input id="gpu-q" className="w-48" value={filters.q ?? ""} onChange={set("q")} />
          </div>
          <div className="space-y-1">
            <Label htmlFor="gpu-simbolo">Simbolo</Label>
            <Input id="gpu-simbolo" className="w-28" value={filters.simbolo ?? ""} onChange={set("simbolo")} />
          </div>
        </div>
        {q.isLoading && <p className="text-sm text-muted">Caricamento…</p>}
        {q.isError && <p className="text-sm text-loss" role="alert">Impossibile leggere le notizie classificate: riprova tra poco.</p>}
        {!q.isLoading && !q.isError && items.length === 0 && <p className="text-sm text-muted">Nessuna notizia classificata.</p>}
        <ul>{items.map((n) => <NewsLine key={n.id} n={n} />)}</ul>
        <div className="flex gap-2">
          {pages.length > 0 && <Button variant="outline" size="sm" onClick={() => setPages((p) => p.slice(0, -1))}>Più recenti</Button>}
          {q.data?.prossimo != null && (
            <Button variant="outline" size="sm" onClick={() => setPages((p) => [...p, q.data!.prossimo!])}>Meno recenti</Button>
          )}
        </div>
      </CardContent>
    </Card>
  );
}

export default function ElaborazioniGpu() {
  const q = useGpu();
  const save = useSaveGpuSwitches();
  const [asking, setAsking] = useState<{ name: GpuSwitch | UmoreSwitch; on: boolean } | null>(null);
  const s = q.data;
  const confirm = () => {
    if (!asking) return;
    const { name, on } = asking;
    save.mutate({ [name]: on }, {
      onSuccess: () => {
        setAsking(null);
        toast.success(`${SWITCHES[name].label}: ${on ? "acceso" : "spento"}`);
      },
      onError: (e) => toast.error(e instanceof ApiError ? e.message : "Salvataggio non riuscito"),
    });
  };
  const m = s?.modello;
  const c = s?.classificazione;
  const sen = s?.sentinella;
  const r = s?.recupero;
  return (
    <div className="space-y-4">
      <PageHeader title="Elaborazioni GPU" />
      <p className="max-w-3xl text-sm text-muted">
        I lavori che girano sulla scheda video del PC di casa. Se il PC è spento o il modello non risponde, SMTrading
        va avanti come sempre: i lavori aspettano e riprendono da soli.
      </p>
      <GpuAdesso />
      {q.isLoading && <p className="text-sm text-muted">Caricamento…</p>}
      {q.error && <p className="text-sm text-loss">Pagina non leggibile: {(q.error as Error).message}</p>}
      {s && m && c && sen && r && (
        <>
          <Card>
            <CardHeader><CardTitle>Notizie lette dal modello locale</CardTitle></CardHeader>
            <CardContent className="space-y-4">
              <div className="flex flex-wrap gap-x-6 gap-y-2">
                {(Object.keys(SWITCHES) as (GpuSwitch | UmoreSwitch)[]).filter((n) => !OPTIONAL_SWITCHES.has(n) || s.interruttori[n as keyof GpuSwitches] !== undefined).map((n) => (
                  <SwitchLine key={n} name={n} s={s} onAsk={(name, on) => setAsking({ name, on })} />
                ))}
              </div>
              {s.documenti && (
                <p className="text-sm text-muted" data-testid="gpu-documenti">
                  Documenti societari: {s.documenti.schede} schede (oggi {s.documenti.schede_oggi})
                  {s.documenti.esito ? ` · ultimo passaggio: ${s.documenti.esito}` : ""}
                  {s.documenti.pdf ? ` · ultimi PDF: ${s.documenti.pdf.letti}, pagine in immagine lette: ${s.documenti.pdf.pagine_immagine}` : ""}
                  {s.documenti.pdf?.motivo ? ` (${s.documenti.pdf.motivo})` : ""}
                </p>
              )}
              <div className="grid gap-4 md:grid-cols-2">
                <div className="space-y-1">
                  <h3 className="text-sm font-semibold">Modello</h3>
                  <Row label="Modello">{m.nome}</Row>
                  <Row label="Indirizzo"><span className="font-mono text-xs">{m.indirizzo}</span></Row>
                  <Row label="Raggiungibile">
                    {m.raggiungibile == null ? "non controllato" : m.raggiungibile ? "sì" : "no"}
                    {m.raggiungibile ? (m.caricato ? " · caricato" : " · a riposo") : ""}
                  </Row>
                  <Row label="Ultima risposta">{when(m.ultima_risposta)}</Row>
                  {m.irraggiungibile_da && <Row label="Non risponde da">{when(m.irraggiungibile_da)}</Row>}
                  {m.ultimo_errore && <Row label="Ultimo errore">{m.ultimo_errore}</Row>}
                  <Row label="Versione"><span className="font-mono text-xs">{m.versione}</span></Row>
                </div>
                <div className="space-y-1">
                  <h3 className="text-sm font-semibold">Classificazione (ogni {c.ogni_minuti} minuti, al massimo {c.massimo_per_giro} a giro)</h3>
                  <Row label="Ultimo giro">
                    {c.ultimo_giro ? `${when(c.ultimo_giro.at)} · ${c.ultimo_giro.esito ?? ""}` : "mai"}
                  </Row>
                  <Row label="In coda" testId="gpu-coda">{num(c.in_coda)}</Row>
                  <Row label="Oggi">{num(c.oggi)} classificate, {num(c.gravi_oggi)} gravi, {num(c.errori_oggi)} errori</Row>
                  <Row label="Secondi per notizia">
                    {c.secondi_per_notizia == null ? "—" : c.secondi_per_notizia.toLocaleString("it-IT")}
                  </Row>
                </div>
                <div className="space-y-1">
                  <h3 className="text-sm font-semibold">Sentinella notizie</h3>
                  <Row label="Stato" testId="gpu-cieca">
                    <StatusBadge tone={BLIND[sen.cieca].tone}>{BLIND[sen.cieca].label}</StatusBadge>
                    {sen.da ? ` dalle ${when(sen.da)}` : ""}
                  </Row>
                  <Row label="Avvisi oggi">{num(sen.avvisi_oggi)}</Row>
                </div>
                <div className="space-y-1">
                  <h3 className="text-sm font-semibold">Recupero notturno ({r.finestra}, {r.per_minuto} al minuto)</h3>
                  <Row label="Notizie passate" testId="gpu-recupero">{num(r.fatte)} fatte, {num(r.da_fare)} da fare</Row>
                  <Row label="Ultima notte">
                    {r.ultima_notte?.notte
                      ? `${r.ultima_notte.notte}: ${num(r.ultima_notte.classificate ?? 0)} classificate, ${num(r.ultima_notte.errori ?? 0)} errori${r.ultima_notte.finito ? " (completato)" : ""}`
                      : "nessuna"}
                  </Row>
                </div>
                {s.ripasso && (
                  <div className="space-y-1">
                    <h3 className="text-sm font-semibold">Ripasso dell'archivio ({s.ripasso.finestra}, dopo il recupero)</h3>
                    <Row label="Notizie da rileggere" testId="gpu-ripasso">
                      {num(s.ripasso.da_fare)} da rileggere, {num(s.ripasso.rilette)} rilette
                    </Row>
                    <Row label="Ultima notte">
                      {s.ripasso.ultima_notte?.notte
                        ? `${s.ripasso.ultima_notte.notte}: ${num(s.ripasso.ultima_notte.classificate ?? 0)} rilette, ${num(s.ripasso.ultima_notte.errori ?? 0)} errori${s.ripasso.ultima_notte.finito ? " (completato)" : ""}`
                        : "nessuna"}
                    </Row>
                  </div>
                )}
              </div>
              <div>
                <h3 className="text-sm font-semibold">Ultime notizie gravi</h3>
                {sen.ultime_gravi.length === 0
                  ? <p className="text-sm text-muted">Nessuna.</p>
                  : <ul>{sen.ultime_gravi.map((n) => <NewsLine key={n.id} n={n} />)}</ul>}
              </div>
            </CardContent>
          </Card>
          <GpuModelli s={s} />
          <FontiEuCard />
          <PodcastCard s={s} />
          <NewsTable />
        </>
      )}
      {asking && (
        <ConfirmDialog
          open
          onOpenChange={(o) => !o && setAsking(null)}
          title={asking.on ? SWITCHES[asking.name].on : SWITCHES[asking.name].off}
          description={SWITCHES[asking.name].what}
          confirmLabel={asking.on ? "Accendi" : "Spegni"}
          destructive={!asking.on}
          pending={save.isPending}
          error={save.error ? (save.error instanceof ApiError ? save.error.message : "Salvataggio non riuscito") : null}
          onConfirm={confirm}
        />
      )}
    </div>
  );
}
