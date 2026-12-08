import { useQuery } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";
import type { OptionChainData, OptionExpiry } from "@/api/optionsTypes";

/** Read only on request (the sheet's «Opzioni» section), never polled: Alpaca's budget. */
export function useOptionExpirations(underlying: string) {
  return useQuery({
    queryKey: ["options", underlying, "expirations"],
    queryFn: () => apiFetch<{ underlying: string; expirations: OptionExpiry[] }>(`/api/options/${encodeURIComponent(underlying)}/expirations`),
    staleTime: 60 * 60_000,
    retry: false,
  });
}

export function useOptionChain(underlying: string, expiry: string | null) {
  return useQuery({
    queryKey: ["options", underlying, "chain", expiry],
    queryFn: () => apiFetch<OptionChainData>(`/api/options/${encodeURIComponent(underlying)}/chain?expiry=${expiry}`),
    enabled: !!expiry,
    staleTime: 60_000,
    retry: false,
  });
}
