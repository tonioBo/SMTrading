import { useQuery } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";
import type { RicercaOverview } from "@/api/types";

/** «Ricerca notturna»: the nights, the candidates, the waiting list and the «non funziona» list (`GET /api/ricerca`,
 * read only, every portal user), read again every minute. */
export function useRicerca() {
  return useQuery({
    queryKey: ["ricerca"],
    queryFn: () => apiFetch<RicercaOverview>("/api/ricerca"),
    refetchInterval: 60_000,
  });
}
