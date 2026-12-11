import { useQuery } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";
import { nextRefreshMs } from "@/lib/sensori";

/** «Sensori del PC» (`GET /api/sensori-pc`, every user): the Windows host's sensors as the worker job last read them
 * from LibreHardwareMonitor (every 5 minutes; the portal never calls the PC). */

export type SensorState = "ok" | "attenzione" | "caldo";
export type Verdict = SensorState | "sconosciuto";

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
  /** sensor id → [[iso time, value]], oldest first */
  storia: Record<string, [string, number][]>;
}

export const sensoriKey = ["sensori-pc"] as const;

/** Refreshed by itself just after the job's next reading (at most every 5 minutes) and when the tab is back. */
export function useSensoriPc() {
  return useQuery({
    queryKey: sensoriKey,
    queryFn: () => apiFetch<PcSensors>("/api/sensori-pc"),
    refetchInterval: (q) => nextRefreshMs(q.state.data?.aggiornato_at ?? null, new Date(), q.state.data?.ogni_minuti),
    refetchOnWindowFocus: true,
  });
}
