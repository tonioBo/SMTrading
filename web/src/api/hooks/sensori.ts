import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";
import { nextRefreshMs } from "@/lib/sensori";

/** «Sensori del PC» (`GET /api/sensori-pc`, every user): the Windows host's sensors as the worker job last read them
 * from LibreHardwareMonitor (every minute; the portal never calls the PC). */

export type SensorState = "ok" | "attenzione" | "caldo";
export type Verdict = SensorState | "sconosciuto";
/** the charts' period */
export type Period = "24h" | "7g" | "30g";

export interface PcSensor {
  id: string;
  etichetta: string;
  nome: string;
  hardware: string;
  tipo: "Temperature" | "Fan" | "Control" | "Power" | "Load";
  unita: string;
  valore: number | null;
  minimo: number | null;
  massimo: number | null;
  ruolo: string | null;
  /** null: not judged (no threshold, or a nonsense reading) */
  stato: SensorState | null;
  soglia: { attenzione: number; caldo: number } | null;
  /** true: the last 24 hours are in `storia` */
  storia: boolean;
}

export interface PcSensorGroup {
  chiave: "cpu" | "gpu" | "scheda_madre" | "dischi" | "ventole";
  titolo: string;
  hardware: string[];
  spiegazione: string;
  stato: SensorState;
  principali: PcSensor[];
  altri: PcSensor[];
}

export interface PcSensors {
  /** the last attempt (null before the first) */
  aggiornato_at: string | null;
  /** the reading shown: the last good one */
  letto_at: string | null;
  raggiungibile: boolean;
  errore: string | null;
  ogni_minuti: number;
  verdetto: Verdict;
  gruppi: PcSensorGroup[];
  periodo: Period;
  /** sensor id → [[iso time, value]] over `periodo`, oldest first, averaged per bucket (≤ ~360 points) */
  storia: Record<string, [string, number][]>;
  /** sensor id → [min, max] of the last 24 hours */
  estremi: Record<string, [number, number]>;
}

export const sensoriKey = ["sensori-pc"] as const;

/** Refreshed by itself just after the job's next reading (about every minute) and when the tab is back; a change of
 * period keeps the page on screen while the new history comes. */
export function useSensoriPc(periodo: Period = "24h") {
  return useQuery({
    queryKey: [...sensoriKey, periodo],
    queryFn: () => apiFetch<PcSensors>(`/api/sensori-pc?periodo=${periodo}`),
    placeholderData: keepPreviousData,
    refetchInterval: (q) => nextRefreshMs(q.state.data?.aggiornato_at ?? null, new Date(), q.state.data?.ogni_minuti),
    refetchOnWindowFocus: true,
  });
}
