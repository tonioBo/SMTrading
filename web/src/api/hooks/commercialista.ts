import { useMutation, useQuery } from "@tanstack/react-query";
import { apiDownload, apiFetch, saveBlob } from "@/api/client";

/** «Commercialista» (`/api/commercialista`, admins only): the tax dossier of each real account, computed at each read. */

export interface ContoFiscale {
  id: string;
  nome: string;
  broker: string;
  intestatario: string;
  /** newest first */
  anni: number[];
}

export interface Voce {
  voce: string;
  importo: string;
  nota: string;
}

export interface Riquadro {
  /** «730» or «Redditi PF» */
  modello: string;
  rigo: string;
  colonna: string;
  cosa: string;
  /** what to copy; «vuoto» (leave it empty) or «manca» (not known) */
  valore: string;
  nota: string;
}

export interface Fascicolo {
  anno: number;
  broker: string;
  intestatario: string;
  /** the last day of the data */
  fine: string;
  parziale: boolean;
  /** a sale cannot be computed: no result at all */
  bloccato: boolean;
  /** the computed cash is the broker's, to the cent */
  quadra: boolean;
  modelli: { anno: number; da_ricontrollare: boolean; testo: string };
  in_breve: Voce[];
  mancano: string[];
  avvisi: string[];
  controlli: { nome: string; esito: "ok" | "avviso" | "no"; testo: string }[];
  riquadri: Riquadro[];
  quadratura: Voce[];
  domande: { testo: string; regola: string }[];
  regole: { regola: string; fonte: string }[];
}

const key = ["commercialista"] as const;

export function useContiFiscali(enabled: boolean) {
  return useQuery({
    queryKey: key,
    enabled,
    queryFn: () => apiFetch<{ promemoria: string; conti: ContoFiscale[] }>("/api/commercialista"),
  });
}

export function useFascicolo(id: string | undefined, anno: number | undefined) {
  return useQuery({
    queryKey: [...key, id, anno],
    enabled: id !== undefined && anno !== undefined,
    queryFn: () => apiFetch<Fascicolo>(`/api/commercialista/${id}/${anno}`),
  });
}

/** A POST, so that the activity log records who downloaded which dossier. */
export function useScaricaFascicolo() {
  return useMutation({
    mutationFn: async ({ id, anno, tipo }: { id: string; anno: number; tipo: "pdf" | "xlsx" }) =>
      saveBlob(await apiDownload(`/api/commercialista/${id}/${anno}/${tipo}`, `fascicolo-${anno}.${tipo}`, { method: "POST" })),
  });
}
