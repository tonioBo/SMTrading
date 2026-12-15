import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";

/** «Raccolta per il Sestante» (`/api/neurograph-raccolta`, admin only): the market data SMTrading already fetches,
 * forwarded to Sestante continuously, in parts. Off by default; on only with the export key. */

export interface RaccoltaSetting {
  on: boolean;
  capacita: string[];
  fornitori_esclusi: string[];
  capacita_ammesse: string[];
  /** the export key is set (without it nothing is collected) */
  chiave: boolean;
}

export interface RaccoltaStatus {
  righe_in_attesa: number;
  /** bytes of the records waiting, and the most the stream holds (review 15/12: beyond it new records are refused) */
  byte_in_attesa?: number;
  byte_max?: number;
  piu_vecchia: string | null;
  /** parts and bytes sent to Sestante today (UTC) */
  parti_oggi: number;
  byte_inviati_oggi: number;
  /** reason -> records not kept */
  scartati: Record<string, number>;
  /** the last part sent */
  ultimo_invio: {
    at: string;
    giorno: string;
    parte: string;
    esito: string;
    http: number | null;
    righe: number;
    byte: number;
    messaggio: string;
  } | null;
  attiva: boolean;
}

export type RaccoltaIn = Partial<Pick<RaccoltaSetting, "on" | "capacita" | "fornitori_esclusi">>;

const settingKey = ["neurograph-raccolta"] as const;
const statusKey = ["neurograph-raccolta", "stato"] as const;

export function useRaccolta() {
  return useQuery({ queryKey: settingKey, queryFn: () => apiFetch<RaccoltaSetting>("/api/neurograph-raccolta") });
}

export function useRaccoltaStatus() {
  return useQuery({
    queryKey: statusKey,
    queryFn: () => apiFetch<RaccoltaStatus>("/api/neurograph-raccolta/stato"),
    refetchInterval: 60_000,
  });
}

export function useSaveRaccolta() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: RaccoltaIn) => apiFetch<RaccoltaSetting>("/api/neurograph-raccolta", { method: "PUT", body }),
    onSuccess: (data) => {
      qc.setQueryData(settingKey, data);
      void qc.invalidateQueries({ queryKey: statusKey });
    },
  });
}
