import { useQuery } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";
import type { LabCode, LabOverview } from "@/api/types";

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
