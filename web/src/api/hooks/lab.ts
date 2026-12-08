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

/** The usage guard's threshold (admin only; the server checks the range and audits it). */
export function useSaveLabGuardThreshold() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (threshold: number) => apiFetch<LabGuard>("/api/lab/guard", { method: "PUT", body: { threshold } }),
    onSuccess: (guard) => {
      qc.setQueryData<LabOverview>(["lab"], (old) => (old ? { ...old, guard } : old));
      void qc.invalidateQueries({ queryKey: ["lab"] });
    },
  });
}
