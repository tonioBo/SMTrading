import { useQuery } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";

/** «Conference call sui risultati» (uso 8, `GET /api/conference-call`, every portal user): the switch, the queue and
 * the newest calls (without their transcript). Only the fields the portal reads. */
export interface ConferenceCallItem {
  id: number;
  simbolo: string;
  stato: string;
  creata_at: string | null;
  riassunta_at: string | null;
}

export interface ConferenceCalls {
  interruttore: boolean;
  modello: string | null;
  in_coda: number;
  calls: ConferenceCallItem[];
}

export function useConferenceCalls() {
  return useQuery({
    queryKey: ["conference-call"],
    queryFn: () => apiFetch<ConferenceCalls>("/api/conference-call"),
    refetchInterval: 5 * 60_000,
  });
}
