import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";

/** «Storico dei prezzi» (`/api/storico-prezzi`, admin only): prices and bars kept in SMTrading's database, the nightly
 * backfill, and the «storico» send to Sestante (off by default). */

export interface StoricoSpace {
  byte: number;
  righe_stimate: number;
  partizioni: number;
}

export interface StoricoBackfillKind {
  simboli: number;
  fatti: number;
  da_fare: number;
  errori: number;
  /** rows not done of instruments taken out of the catalog: skipped, resumed if reactivated (missing on an older api) */
  sospesi?: number;
  candele: number;
  chiamate: number;
  con_nota: number;
  /** the oldest instant reached by the rows still running */
  fino_a: string | null;
  obiettivo: string | null;
  percentuale: number | null;
}

export interface StoricoWriterStats {
  processo: string;
  prezzi: { in_coda: number; tenuti: number; uguali: number; scartati: number; scritti: number; errori: number };
  candele: { in_coda: number; scartati: number; scritti: number; errori: number };
  at: string;
}

/** The kinds of the kept data («storico dei dati», since 04/12/2026). */
export type StoricoDatiKind = "notizie" | "macro" | "sentimento" | "previsioni" | "eventi";

export interface StoricoDatiTable {
  righe: number;
  byte: number;
  ultima_scrittura: string | null;
}

export interface StoricoDati {
  tipi: Record<StoricoDatiKind, StoricoDatiTable>;
  righe_oggi: Record<StoricoDatiKind, number>;
  /** the one-off backfill of the macro series' past (FRED series, ECB groups, Eurostat indicators) */
  recupero_macro: { voci: number; fatte: number; in_errore: number; da_fare: number; righe: number };
  /** the collector's last steps (notizie, mondo, istantanea, recupero), each with its time */
  lavoro: Record<string, { at: string; [k: string]: unknown }> | null;
}

export interface StoricoStatus {
  attivo: boolean;
  spazio: Record<"price_ticks" | "bars_1m" | "bars_1d", StoricoSpace>;
  byte_totali: number;
  recupero: Record<"1d" | "1m", StoricoBackfillKind>;
  aggiornamento_serale: { giorno: string; aggiornati: number; simboli: number };
  righe_oggi: { prezzi: number; "1m": number; "1d": number };
  scrittura: StoricoWriterStats[];
  ultima_passata: { at: string; flusso?: string; flusso_nota?: string; [k: string]: unknown } | null;
  /** how far back the backfill goes: years of daily bars (as far as a provider has them), days of minutes (more for
   * the symbols the price stream follows), and the feed of the US bars ("sip": every exchange) */
  obiettivi?: { anni_1d: number; giorni_1m: number; giorni_1m_seguiti: number; flusso: string };
  /** news, macro series, sentiment, prediction quotes and calendar events kept as they are read */
  dati?: StoricoDati;
}

export interface StoricoSendKind {
  confermati: number;
  da_rimandare: number;
  rifiutati: number;
  ultimo_giorno: string | null;
}

export interface StoricoNeurograph {
  on: boolean;
  tipi: string[];
  tipi_ammessi: string[];
  /** the export key is set (without it nothing is sent) */
  chiave: boolean;
  stato: {
    tipi: Record<string, StoricoSendKind>;
    ultimo_invio: { tipo: string; giorno: string; versione: number; esito: string; http: number | null; righe: number; messaggio: string; at: string } | null;
  };
}

export type StoricoNeurographIn = Partial<Pick<StoricoNeurograph, "on" | "tipi">>;

const statusKey = ["storico-prezzi", "stato"] as const;
const ngKey = ["storico-prezzi", "neurograph"] as const;

export function useStoricoStatus() {
  return useQuery({
    queryKey: statusKey,
    queryFn: () => apiFetch<StoricoStatus>("/api/storico-prezzi/stato"),
    refetchInterval: 60_000,
  });
}

export function useStoricoNeurograph() {
  return useQuery({ queryKey: ngKey, queryFn: () => apiFetch<StoricoNeurograph>("/api/storico-prezzi/neurograph") });
}

export function useSaveStoricoNeurograph() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: StoricoNeurographIn) =>
      apiFetch<StoricoNeurograph>("/api/storico-prezzi/neurograph", { method: "PUT", body }),
    onSuccess: (data) => qc.setQueryData(ngKey, data),
  });
}
