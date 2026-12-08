import { useQuery } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";
import type { LavoriNotturni } from "@/api/types";

/** «Lavori notturni»: the night jobs, how the last night went and the night strategies with their
 * limits (`GET /api/lavori-notturni`, read only, every portal user), read again every minute. */
export function useLavoriNotturni() {
  return useQuery({
    queryKey: ["lavori-notturni"],
    queryFn: () => apiFetch<LavoriNotturni>("/api/lavori-notturni"),
    refetchInterval: 60_000,
  });
}
