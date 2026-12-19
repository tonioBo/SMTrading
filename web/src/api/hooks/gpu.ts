import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";

/** «Elaborazioni GPU» (`/api/elaborazioni-gpu`, admin only): the jobs that run on the home PC's GPU, today the local
 * model reading the news. The model's status is what the worker last saw (the portal never calls the PC). */

/** uso 6, the companies' official documents read by the model (off by default; absent from an older backend);
 * `documenti_pdf` (E22): the PDFs of the press releases too, their pictures with the model of the job `visione` */
export type DocSwitch = "documenti" | "documenti_ue" | "documenti_pdf";
/** the «prima dei conti» cards (use n. 7 of the 16 GB card, 11/12): off by default, absent from an older backend */
export type PrimaDeiContiSwitch = "prima_dei_conti" | "prima_dei_conti_telegram";
/** uso n. 8, the results conference calls (off by default; absent from an older backend) */
export type CallSwitch = "conference_call";
/** E10: the evening silent message of the grave news on titles not ours (on by default; absent from an older backend;
 * it reads the database only, the model is not needed) */
export type SeraSwitch = "notizie_sera";
/** the five pieces of information for the agents of 16/12 (smtrading.informazioni): off by default, absent from an
 * older backend; `internal_dealing` reads the SEC Form 4 by code (no model, no master needed) */
export type InfoSwitch = "banche_centrali" | "dati_macro" | "internal_dealing" | "legami" | "voci";
/** the agents' protection from instructions hidden in the texts (on by default; patterns only, no model needed; absent
 * from an older backend) */
export type ProtezioneSwitch = "protezione_testi";
/** the headlines in Italian on «Notizie» (off by default, its own model; absent from an older backend) */
export type TraduzioneSwitch = "traduzione_notizie";
/** the monthly PDF report (off by default; without the model its comment is made of fixed sentences; absent from an
 * older backend) */
export type ResocontoSwitch = "resoconto_mensile";
export type GpuSwitch = "modello" | "classificazione" | "sentinella" | "recupero" | "ripasso" | "riassunti" | DocSwitch
  | PrimaDeiContiSwitch | CallSwitch | SeraSwitch | InfoSwitch | ProtezioneSwitch
  | TraduzioneSwitch | ResocontoSwitch;
/** the daily podcast's switches (on by default; they do not depend on `modello`); `podcast_voce_b` (E16: the voice B,
 * VoxCPM2 through the bus SMMesh only, no other voice when it fails) is OFF by default and absent from an older backend */
export type PodcastSwitch = "podcast" | "podcast_ita" | "podcast_usa" | "podcast_voce_b";
/** «umore dei social» (off by default; they depend on `modello`); absent from an older backend */
export type UmoreSwitch = "umore" | "umore_avviso";
/** `ripasso`, `riassunti` (uso 4), the documents' (uso 6), «prima dei conti»'s (uso 7) and the conference calls'
 * (uso 8): off by default, absent from an older backend */
type NewSwitch = "ripasso" | "riassunti" | DocSwitch | PrimaDeiContiSwitch | CallSwitch | SeraSwitch | InfoSwitch
  | ProtezioneSwitch | TraduzioneSwitch | ResocontoSwitch;
export type GpuSwitches = Record<Exclude<GpuSwitch, NewSwitch>, boolean>
  & Partial<Record<NewSwitch | PodcastSwitch | UmoreSwitch, boolean>>;

/** a title the news item involves, verified (prompt r3) */
export interface GpuTitolo {
  simbolo: string;
  ruolo: "principale" | "concorrente" | "fornitore" | "cliente" | "acquirente" | "acquisito" | "citato";
  direzione: "positiva" | "negativa" | "neutra";
}

export interface GpuNotizia {
  id: number;
  news_id: number;
  titolo: string;
  link: string | null;
  fonte: string | null;
  pubblicata: string | null;
  simbolo: string | null;
  simbolo_modello: string | null;
  etichette: string[];
  tipo: string | null;
  direzione: string | null;
  importanza: number | null;
  grave_modello: boolean | null;
  grave_regola: boolean | null;
  motivo: string | null;
  /** the Italian summary and the titles involved (prompt r3; absent or null on older readings) */
  riassunto?: string | null;
  titoli?: GpuTitolo[];
  versione?: string;
  /** the same fact told by several sources */
  fatto_id?: number | null;
  n_fonti?: number | null;
  avviso: string | null;
  /** the sentinel's case: a title held on a real-money account, in watch there (entry signal, open entry order), or
   * held and hit by a news item on another company (indiretto) */
  avviso_per?: "portafoglio" | "osservazione" | "indiretto" | null;
  classificata: string | null;
}

export interface GpuGiro {
  at?: string;
  classificate?: number;
  errori?: number;
  secondi_medi?: number | null;
  esito?: string;
  [k: string]: unknown;
}

/** the jobs whose model is chosen on the page (backend `newsllm.settings.JOBS`) */
export type GpuJob = "classificazione" | "podcast" | "fonti_eu" | "umore" | "riassunti" | "documenti" | "prima_dei_conti"
  | "conference_call" | "banche_centrali" | "dati_macro" | "legami" | "voci" | "traduzione_notizie"
  | "resoconto_mensile" | "visione";
/** jobs with no model until one is chosen (backend `settings.UNSET_JOBS`): null = «nessuno», the job does nothing */
export const UNSET_JOBS: readonly GpuJob[] = ["fonti_eu", "umore", "riassunti", "documenti", "prima_dei_conti",
  "conference_call", "banche_centrali", "dati_macro", "legami", "voci", "traduzione_notizie", "resoconto_mensile", "visione"];

export interface GpuModelli {
  /** null: a job of UNSET_JOBS without a model (it does nothing); absent: an older backend without that job */
  scelti: Partial<Record<GpuJob, string | null>>;
  /** the jobs that may have no model (`newsllm.settings.UNSET_JOBS`) */
  opzionali?: GpuJob[];
  /** the whitelist: the models llama-swap serves (tools/windows/llm/config.yaml) */
  disponibili: { nome: string; etichetta: string }[];
  /** the jobs with a whitelist of their own (the pictures' job: vision models only); absent from an older backend */
  per_lavoro?: Partial<Record<GpuJob, { nome: string; etichetta: string }[]>>;
  predefinito: string;
}

export interface GpuStatus {
  interruttori: GpuSwitches;
  /** absent from an older backend */
  modelli?: GpuModelli;
  /** uso 6: the cards of the official documents (absent from an older backend) */
  documenti?: { schede: number; schede_oggi: number; esito: string | null;
    ultimo_giro: { at?: string; letti?: number; errori?: number } | null;
    /** the last pass with PDFs (E22; null or absent: never, or switched off) */
    pdf?: { letti: number; pagine_immagine: number; motivo: string | null } | null };
  modello: {
    indirizzo: string;
    nome: string;
    versione: string;
    raggiungibile: boolean | null;
    caricato: boolean | null;
    controllato_at: string | null;
    ultima_risposta: string | null;
    irraggiungibile_da: string | null;
    ultimo_errore: string | null;
  };
  classificazione: {
    ultimo_giro: GpuGiro | null;
    in_coda: number;
    oggi: number;
    errori_oggi: number;
    gravi_oggi: number;
    secondi_per_notizia: number | null;
    ogni_minuti: number;
    massimo_per_giro: number;
  };
  sentinella: { cieca: "attiva" | "ferma" | "spenta"; da: string | null; avvisi_oggi: number; ultime_gravi: GpuNotizia[] };
  recupero: {
    fatte: number;
    da_fare: number;
    finestra: string;
    per_minuto: number;
    ultima_notte: GpuNotte | null;
  };
  /** the archive read again by the current prompt and model (absent from an older backend) */
  ripasso?: { da_fare: number; rilette: number; finestra: string; ultima_notte: GpuNotte | null };
}

export interface GpuNotte { notte?: string; classificate?: number; errori?: number; ultimo_at?: string; finito?: boolean }

export interface GpuNewsFilters {
  tipo?: string;
  direzione?: string;
  grave?: "true" | "false";
  simbolo?: string;
  importanza?: "1" | "2" | "3";
  /** words of the headline */
  q?: string;
  prima_di?: number;
}

const key = ["elaborazioni-gpu"] as const;

export function useGpu() {
  return useQuery({
    queryKey: key,
    queryFn: () => apiFetch<GpuStatus>("/api/elaborazioni-gpu"),
    refetchInterval: 60_000,
  });
}

export function useGpuNews(filters: GpuNewsFilters) {
  const params = new URLSearchParams();
  for (const [k, v] of Object.entries(filters)) if (v !== undefined && v !== "") params.set(k, String(v));
  const qs = params.toString();
  return useQuery({
    queryKey: [...key, "notizie", qs],
    queryFn: () => apiFetch<{ items: GpuNotizia[]; prossimo: number | null }>(
      `/api/elaborazioni-gpu/notizie${qs ? `?${qs}` : ""}`),
    placeholderData: keepPreviousData,
  });
}

export function useSaveGpuSwitches() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: Partial<GpuSwitches>) =>
      apiFetch<GpuStatus>("/api/elaborazioni-gpu/interruttori", { method: "PUT", body }),
    onSuccess: (data) => qc.setQueryData(key, data),
  });
}

export function useSaveGpuModels() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: Partial<Record<GpuJob, string | null>>) =>
      apiFetch<GpuStatus>("/api/elaborazioni-gpu/modelli", { method: "PUT", body }),
    onSuccess: (data) => qc.setQueryData(key, data),
  });
}

/** «Fonti europee» (uso 5, `/api/elaborazioni-gpu/fonti-eu`): the European sources for the European account, each with
 * its own switch (all off after deploy) and the outcome of its terms check. */
export interface FonteEu {
  codice: string;
  nome: string;
  url: string;
  lingua: string;
  paese: string;
  termini: string;
  esito_termini: "consentita" | "dubbia" | "da_verificare";
  simbolo: string | null;
  acceso: boolean;
  ultima: { voci: number; nuove: number; errore: string | null } | null;
}

export interface FontiEu {
  acceso: boolean;
  modello: string | null;
  fonti: FonteEu[];
  raccolta: { at: string | null; ogni_minuti: number };
  traduzione: { at?: string; tradotte?: number; errori?: number; esito?: string } | null;
  in_coda: number | null;
  oggi: number;
}

const fontiKey = [...key, "fonti-eu"] as const;

export function useFontiEu() {
  return useQuery({
    queryKey: fontiKey,
    queryFn: () => apiFetch<FontiEu>("/api/elaborazioni-gpu/fonti-eu"),
    refetchInterval: 60_000,
  });
}

export function useSaveFontiEu() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { fonti_eu?: boolean; fonti?: Record<string, boolean> }) =>
      apiFetch<FontiEu>("/api/elaborazioni-gpu/fonti-eu", { method: "PUT", body }),
    onSuccess: (data) => qc.setQueryData(fontiKey, data),
  });
}

/** The panel «Adesso» (`/api/elaborazioni-gpu/adesso`, viewer included): the work running now on the GPU, the next
 * one, the model and tonight's backfill. Polled every ADESSO_POLL_MS while the tab is visible, never while hidden. */
export type GpuLavoro = "giro" | "recupero" | "ripasso" | "podcast" | "fonti_eu" | "umore" | "documenti";

export interface GpuAdesso {
  ora: string;
  lavori: {
    lavoro: GpuLavoro;
    iniziato_at: string | null;
    aggiornato_at: string | null;
    fatti: number | null;
    totale: number | null;
    /** the podcast's: fatti | testo | voce | invio | salvataggio */
    fase: string | null;
    edizione: string | null;
  }[];
  prossimo: {
    giro_at: string | null;
    recupero_at: string | null;
    podcast: { edizione: string; nome: string; bandiera: string; at: string } | null;
  };
  modello: {
    stato: "caricato" | "dormiente" | "irraggiungibile" | "spento" | "sconosciuto";
    controllato_at: string | null;
    ultima_risposta: string | null;
    irraggiungibile_da: string | null;
    secondi_medi: number | null;
    /** the model is answering a request now, SMTrading's jobs or not (null: model off or not told) */
    occupato: boolean | null;
    richieste_in_corso: number | null;
  };
  stanotte: {
    finestra: string;
    dalle: string;
    alle: string;
    in_corso: boolean;
    acceso: boolean;
    fatte: number;
    da_fare: number;
    totale: number;
    classificate: number;
    errori: number;
    per_minuto: number;
    /** true: tonight's measured rate; false: the nominal one */
    misurato: boolean;
    fine_stimata: string | null;
    /** the nights left at this rate (0: done; null: no rate) */
    notti: number | null;
    avvisi_oggi: number;
    /** the ripasso tonight (absent from an older backend) */
    ripasso?: { acceso: boolean; da_fare: number; rilette: number; errori: number };
  };
  ultima_ora: { classificate: number; errori: number };
  ultime: {
    id: number;
    titolo: string;
    simbolo: string | null;
    tipo: string | null;
    esito: "ok" | "errore";
    grave: boolean;
    classificata: string | null;
  }[];
  /** the GPU's queue («regista della scheda»; absent from an older backend) */
  regista?: GpuRegista;
}

/** One request on the card or waiting for it: the job, its label and class, the model, the seconds */
export interface GpuRichiesta {
  lavoro: string;
  etichetta: string;
  classe: string;
  modello: string;
  /** running: seconds since granted */
  da_s?: number;
  /** waiting: seconds in line */
  attesa_s?: number;
}

export interface GpuCambio {
  at: string;
  da: string | null;
  a: string | null;
  perche: string;
  lavoro: string | null;
}

/** `newsllm.regista.stato`: {attivo: false} when its Redis state cannot be read (requests go straight) */
export interface GpuRegista {
  attivo: boolean;
  banco?: { chi: string; dal: string | null } | null;
  modello?: string | null;
  caricato_dal?: string | null;
  ultima_attivita?: string | null;
  in_corso?: GpuRichiesta[];
  in_coda?: GpuRichiesta[];
  per_lavoro?: Record<string, number>;
  cambi?: GpuCambio[];
  cambi_oggi?: number;
}

export const ADESSO_POLL_MS = 10_000;

function tabHidden(): boolean {
  return typeof document !== "undefined" && document.visibilityState === "hidden";
}

export function useGpuAdesso() {
  return useQuery({
    queryKey: [...key, "adesso"],
    queryFn: () => apiFetch<GpuAdesso>("/api/elaborazioni-gpu/adesso"),
    refetchInterval: () => (tabHidden() ? false : ADESSO_POLL_MS),
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: true,
  });
}

/** «Umore dei social» on the Plancia (`/api/elaborazioni-gpu/umore`, owner 12/12): Bluesky only, never Reddit. Today's
 * posts collected and read by the local model, the titles talked about today with their mood (`tono_medio` -2..+2),
 * the alerts on the titles held on a real-money account first. */
export type UmoreSegnale = "picco_menzioni" | "tono_crollato" | "possibile_pump";

export interface UmoreTitolo {
  simbolo: string;
  in_portafoglio: boolean;
  /** the 30 days before hold posts; false: «storico in costruzione», no alert and no signal against an empty baseline */
  storico: boolean;
  avviso: boolean;
  menzioni: number;
  tono_medio: string | null;
  media_30g: string | null;
  rapporto: string | null;
  segnali: UmoreSegnale[];
}

export interface GpuUmore {
  fonte: string;
  acceso: boolean;
  /** why the job does nothing (spento, modello locale spento, nessun modello scelto, nessuna fonte accesa); null: works */
  fermo: string | null;
  ultimo_giro_at: string | null;
  ultima_lettura_at: string | null;
  oggi: { raccolti: number; letti: number };
  titoli: UmoreTitolo[];
}

export function useGpuUmore(enabled = true) {
  return useQuery({
    queryKey: [...key, "umore"],
    enabled,
    queryFn: () => apiFetch<GpuUmore>("/api/elaborazioni-gpu/umore"),
    refetchInterval: 5 * 60_000,
  });
}

/** The digests for the agents (uso 4, `/api/elaborazioni-gpu/riassunti`): the switch and the last 7 days' counts,
 * today first. */
export interface GpuRiassunti {
  interruttore: boolean;
  modello: string | null;
  serviti: { giorno: string; chiamate: number; riassunti: number; risparmio_pct: number | null }[];
}

export function useGpuRiassunti() {
  return useQuery({
    queryKey: [...key, "riassunti"],
    queryFn: () => apiFetch<GpuRiassunti>("/api/elaborazioni-gpu/riassunti"),
    refetchInterval: 5 * 60_000,
  });
}
