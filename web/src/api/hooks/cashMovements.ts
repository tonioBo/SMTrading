import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";
import { portfoliosKey } from "@/api/hooks/portfolios";
import type { CashMovement, CashMovementFilters, CashMovementSettings, CashMovementsStatus } from "@/api/types";

export const cashMovementsKey = ["cash-movements"] as const;
export const CASH_MOVEMENTS_MS = 60_000;

export function useCashMovements(filters: CashMovementFilters) {
  const params = new URLSearchParams();
  if (filters.link_id) params.set("link_id", filters.link_id);
  if (filters.category) params.set("category", filters.category);
  const qs = params.toString();
  return useQuery({
    queryKey: [...cashMovementsKey, "list", filters],
    queryFn: () => apiFetch<CashMovement[]>(`/api/cash-movements${qs ? `?${qs}` : ""}`),
    refetchInterval: CASH_MOVEMENTS_MS,
  });
}

export function useCashMovementsStatus() {
  return useQuery({
    queryKey: [...cashMovementsKey, "status"],
    queryFn: () => apiFetch<CashMovementsStatus>("/api/cash-movements/status"),
    refetchInterval: CASH_MOVEMENTS_MS,
  });
}

function useInvalidate() {
  const qc = useQueryClient();
  return () => {
    void qc.invalidateQueries({ queryKey: cashMovementsKey });
    void qc.invalidateQueries({ queryKey: portfoliosKey });
  };
}

export function useSaveCashMovementSettings() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: (body: Partial<CashMovementSettings>) =>
      apiFetch<CashMovementSettings>("/api/cash-movements/settings", { method: "PUT", body }),
    onSuccess: invalidate,
  });
}

/** «Registra»: books the movement once (the Idempotency-Key is the dialog's). */
export function useRegisterCashMovement() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: ({ id, portfolioId, key }: { id: number; portfolioId?: string; key: string }) =>
      apiFetch<CashMovement>(`/api/cash-movements/${id}/register`, {
        method: "POST",
        body: portfolioId ? { portfolio_id: portfolioId } : {},
        idempotencyKey: key,
      }),
    onSuccess: invalidate,
  });
}

export function useIgnoreCashMovement() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: ({ id, reason }: { id: number; reason: string }) =>
      apiFetch<CashMovement>(`/api/cash-movements/${id}/ignore`, { method: "POST", body: { reason } }),
    onSuccess: invalidate,
  });
}
