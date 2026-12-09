import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";

/** «Elaborazioni GPU» (`/api/elaborazioni-gpu`, admin only): the jobs that run on the home PC's GPU, today the local
 * model reading the news. The model's status is what the worker last saw (the portal never calls the PC). */

export type GpuSwitch = "modello" | "classificazione" | "sentinella" | "recupero";
/** the daily podcast's switches (on by default; they do not depend on `modello`) */
export type PodcastSwitch = "podcast" | "podcast_ita" | "podcast_usa";
export type GpuSwitches = Record<GpuSwitch, boolean> & Partial<Record<PodcastSwitch, boolean>>;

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
  avviso: string | null;
  /** the sentinel's case: a title held on a real-money account, or in watch there (entry signal, open entry order) */
  avviso_per?: "portafoglio" | "osservazione" | null;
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

export interface GpuStatus {
  interruttori: GpuSwitches;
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
    ultima_notte: { notte?: string; classificate?: number; errori?: number; ultimo_at?: string; finito?: boolean } | null;
  };
}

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
