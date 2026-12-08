import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";
import type { LabCode, LabGuard, LabOverview } from "@/api/types";

/** «Sperimentatore»: the Laboratorio's strategies, runs, nights and cage (`GET /api/lab`,
 * read only, every portal user), read again every minute. */
export function useLabOverview() {
  return useQuery({
    queryKey: ["lab"],
    queryFn: () => apiFetch<LabOverview>("/api/lab"),
    refetchInterval: 60_000,
  });
}

/** The frozen code of a lab strategy, read only when shown (it never changes). */
export function useLabCode(ref: string, enabled: boolean) {
  return useQuery({
    queryKey: ["lab", "code", ref],
    queryFn: () => apiFetch<LabCode>(`/api/lab/${encodeURIComponent(ref)}/code`),
    enabled,
    staleTime: Infinity,
  });
}

/** The usage guard's thresholds, weekly and/or 5-hour (admin only; the server checks the ranges and audits them). */
export function useSaveLabGuardThreshold() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { threshold?: number; five_hour_threshold?: number }) =>
      apiFetch<LabGuard>("/api/lab/guard", { method: "PUT", body }),
    onSuccess: (guard) => {
      qc.setQueryData<LabOverview>(["lab"], (old) => (old ? { ...old, guard } : old));
      void qc.invalidateQueries({ queryKey: ["lab"] });
    },
  });
}
