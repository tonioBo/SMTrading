import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";

/** The monthly PDF reports (`/api/resoconti-mensili`), shown on «Portafogli»: prepared on the 1st of the month when the
 * switch `resoconto_mensile` of «Elaborazioni GPU» is on, or on demand by an admin. */

export interface ResocontoMensile {
  id: number;
  /** "2026-11" */
  mese: string;
  /** "novembre 2026" */
  nome: string;
  parziale: boolean;
  fino_al: string;
  origine: "programma" | "richiesta";
  sintesi: {
    risultato_eur: string | null;
    risultato_pct: string | null;
    operazioni_chiuse: number;
    /** what the sources had not given yet ([]: complete) */
    manca?: string[];
  };
  commento: { fonte: "modello" | "frasi fisse" | null; esito: string | null };
  pdf_bytes: number;
  creato_at: string;
}

export interface ResocontiMensili {
  items: ResocontoMensile[];
  /** the month being prepared now */
  in_corso: string | null;
  interruttore: boolean;
  modello: string | null;
  /** the last preparation; {} before the first */
  stato: { esito?: "ok" | "errore" | "attesa" | "in_corso"; at?: string; mese?: string; errore?: string; manca?: string[] };
}

const key = ["resoconti-mensili"] as const;

export function useResocontiMensili() {
  return useQuery({
    queryKey: key,
    queryFn: () => apiFetch<ResocontiMensili>("/api/resoconti-mensili"),
    refetchInterval: (q) => (q.state.data?.in_corso ? 5_000 : 300_000),
  });
}

export function usePreparaResoconto() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (mese: "scorso" | "corrente") =>
      apiFetch<{ avviato: string }>("/api/resoconti-mensili/genera", { method: "POST", body: { mese } }),
    onSuccess: () => qc.invalidateQueries({ queryKey: key }),
  });
}

export const resocontoPdfUrl = (id: number) => `/api/resoconti-mensili/${id}/pdf`;
