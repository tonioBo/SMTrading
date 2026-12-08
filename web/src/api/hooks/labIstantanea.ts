import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";

/** The lab's nightly snapshot (`/api/lab-istantanea`, admin only): the switch of its Sestante step (off by default)
 * and what the last nights collected (Yahoo fundamentals, Sestante answers). */

export interface LabIstantanea {
  sestante_on: boolean;
  titoli_sestante: number;
  strumenti: string[];
  fondamentali: { giorno: string | null; righe: number };
  /** errori: Sestante's errors only; senza_barre: symbols with too short a history (no call made) */
  sestante: {
    giorno: string | null;
    ok: number;
    errori: number;
    senza_barre: number;
  };
}

const key = ["lab-istantanea"] as const;

export function useLabIstantanea() {
  return useQuery({
    queryKey: key,
    queryFn: () => apiFetch<LabIstantanea>("/api/lab-istantanea"),
  });
}

export function useSaveLabIstantanea() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { sestante_on: boolean }) =>
      apiFetch<LabIstantanea>("/api/lab-istantanea", { method: "PUT", body }),
    onSuccess: (data) => qc.setQueryData(key, data),
  });
}
