import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { apiFetch } from "@/api/client";
import { CONNECTED_POLL_MS, LIVE_REFETCH_MS, dashboardKey, isDashboardEvent, recentExecutionsKey } from "@/api/hooks/dashboard";
import { openPositionsKey } from "@/api/hooks/positions";
import type {
  BrokerFeeRequest,
  CashMove,
  Composition,
  EquityPeriod,
  JournalType,
  Order,
  OrderInput,
  OrderPreview,
  Performance,
  Portfolio,
  PortfolioBrief,
  PortfolioCreate,
  PortfolioPatch,
  Position,
  ResetRequest,
  ResetResult,
  RiskProfile,
  TradabilityCheck,
  Transaction,
  TransactionPage,
  Valuation,
} from "@/api/types";
import { useLiveMessage, useLiveSocket } from "@/lib/ws";
import { throttle } from "@/lib/throttle";
import { zonedDayEnd, zonedDayStart } from "@/lib/zonedDate";

export const portfoliosKey = ["portfolios"] as const;
/** the list including the archived portfolios (`?include_archived=1`) */
const portfoliosWithArchivedKey = ["portfolios-with-archived"] as const;
/** every portfolio that is not archived (`?all=1`): under `portfoliosKey`, so its
 * invalidations reach it */
const allPortfoliosKey = ["portfolios", { all: true }] as const;
const portfolioKey = (id: string) => ["portfolios", id] as const;

export const POSITIONS_REFRESH_MS = 10_000;
export const TX_PAGE_SIZE = 50;

/** Journal types an admin may reverse: executions are corrected with an opposite order. */
const NON_REVERSIBLE: ReadonlySet<JournalType> = new Set([
  "TRADE",
  "LIQUIDATION",
  "CORPORATE_ACTION",
  "REVERSAL",
]);

export function isReversible(tx: Transaction): boolean {
  return !NON_REVERSIBLE.has(tx.type) && tx.reversed_by == null;
}

/** Open (non-final) order statuses: these can be canceled. */
export const OPEN_ORDER_STATUSES: ReadonlySet<string> = new Set(["new", "held", "queued", "pending", "triggered", "partially_filled"]);

/**
 * The portfolios of the general views: only the real-money ones (owner 09/12, the
 * server's `general_portfolio_ids`). `all`: every portfolio that is not archived (the
 * configuration pages and their pickers: the Laboratorio, a test portfolio);
 * `includeArchived`: every portfolio, archived ones too.
 */
export function usePortfolios({ includeArchived = false, all = false }: { includeArchived?: boolean; all?: boolean } = {}) {
  return useQuery({
    queryKey: includeArchived ? portfoliosWithArchivedKey : all ? allPortfoliosKey : portfoliosKey,
    queryFn: () => apiFetch<Portfolio[]>(includeArchived ? "/api/portfolios?include_archived=1" : all ? "/api/portfolios?all=1" : "/api/portfolios"),
  });
}

/** Revisione 15/12 (I4): the portfolio page kept the equity, the day's P&L and the open
 * orders of when it was opened. They poll as the dashboard does (CONNECTED_POLL_MS, not
 * while the tab is hidden) and `usePortfolioLiveRefresh` refetches them on its events. */
export const PORTFOLIO_POLL_MS = CONNECTED_POLL_MS;
/** the parts of a portfolio page that a live event (order, cash, risk) changes */
const LIVE_PARTS = new Set(["valuation", "orders", "positions", "composition"]);

/** Every portfolio, archived ones too, by name and without valuing any (revisione 15/12:
 * the pages that only name the portfolios valued the 36 archived ones). */
export function usePortfolioNames() {
  return useQuery({
    queryKey: ["portfolio-names"],
    queryFn: () => apiFetch<PortfolioBrief[]>("/api/portfolios?brief=1"),
    staleTime: 60_000,
  });
}

export function usePortfolio(id: string) {
  return useQuery({
    queryKey: portfolioKey(id),
    queryFn: () => apiFetch<Portfolio>(`/api/portfolios/${id}`),
    refetchInterval: PORTFOLIO_POLL_MS,
    refetchIntervalInBackground: false,
  });
}

/** Refetches the portfolio, its valuation, orders, positions and composition when a
 * dashboard event of this portfolio arrives (one carrying another `portfolio_id` is
 * ignored), at most once per LIVE_REFETCH_MS (leading and trailing). */
export function usePortfolioLiveRefresh(id: string) {
  const qc = useQueryClient();
  const refresh = useMemo(
    () =>
      throttle(() => {
        if (typeof document !== "undefined" && document.visibilityState === "hidden") return;
        void qc.invalidateQueries({
          predicate: (q) =>
            q.queryKey[0] === "portfolios" &&
            q.queryKey[1] === id &&
            (q.queryKey.length === 2 || LIVE_PARTS.has(String(q.queryKey[2]))),
        });
      }, LIVE_REFETCH_MS),
    [qc, id],
  );
  useEffect(() => () => refresh.cancel(), [refresh]);
  useLiveMessage("event", (event) => {
    if (!isDashboardEvent(event.type)) return;
    if (event.portfolio_id != null && event.portfolio_id !== id) return;
    refresh.call();
  });
}

/** «Strumenti presso il broker»: `symbols` as the portfolio's broker takes them, plus the
 * universes of its approved strategies (no symbols: the universes only). */
export function useTradability(id: string, symbols: string[], refresh = false) {
  const query = new URLSearchParams({ symbols: symbols.join(",") });
  if (refresh) query.set("refresh", "true");
  return useQuery({
    queryKey: [...portfolioKey(id), "tradability", symbols.join(","), refresh],
    queryFn: () => apiFetch<TradabilityCheck>(`/api/portfolios/${id}/tradability?${query}`),
    staleTime: 60_000,
  });
}

export function useValuation(id: string) {
  return useQuery({
    queryKey: [...portfolioKey(id), "valuation"],
    queryFn: () => apiFetch<Valuation>(`/api/portfolios/${id}/valuation`),
    refetchInterval: PORTFOLIO_POLL_MS,
    refetchIntervalInBackground: false,
  });
}

export function usePositions(id: string) {
  return useQuery({
    queryKey: [...portfolioKey(id), "positions"],
    queryFn: () => apiFetch<Position[]>(`/api/portfolios/${id}/positions`),
    refetchInterval: POSITIONS_REFRESH_MS,
  });
}

export const COMPOSITION_REFRESH_MS = 60_000;

/** «Composizione»: positions with EUR value and weight, by asset class and by currency. */
export function useComposition(id: string) {
  return useQuery({
    queryKey: [...portfolioKey(id), "composition"],
    queryFn: () => apiFetch<Composition>(`/api/portfolios/${id}/composition`),
    refetchInterval: COMPOSITION_REFRESH_MS,
  });
}

export function usePerformance(id: string, period: EquityPeriod) {
  return useQuery({
    queryKey: [...portfolioKey(id), "performance", period],
    queryFn: () => apiFetch<Performance>(`/api/portfolios/${id}/performance?period=${period}`),
  });
}

/** the orders shown at first, and the most the server gives (MAX_ORDER_LIMIT) */
export const ORDERS_PAGE = 100;
export const ORDERS_MAX = 500;

/** `status`: an API status filter ("open", "filled", ...) or "" for every order. Asks for
 * one more than `limit` (up to ORDERS_MAX) so the page can tell the list is cut. */
export function useOrders(id: string, status: string, limit: number = ORDERS_PAGE) {
  const query = new URLSearchParams();
  if (status) query.set("status", status);
  query.set("limit", String(Math.min(limit + 1, ORDERS_MAX)));
  return useQuery({
    queryKey: [...portfolioKey(id), "orders", status, limit],
    queryFn: () => apiFetch<Order[]>(`/api/portfolios/${id}/orders?${query}`),
    refetchInterval: PORTFOLIO_POLL_MS,
    refetchIntervalInBackground: false,
  });
}

export function useRiskProfiles() {
  return useQuery({ queryKey: ["risk-profiles"], queryFn: () => apiFetch<RiskProfile[]>("/api/risk-profiles") });
}

export interface TransactionFilters {
  type: string; // a JournalType or "" for all
  from: string; // yyyy-mm-dd or ""
  to: string; // yyyy-mm-dd or ""
}

/** Query string of the filters: day bounds in the portfolio's timezone, ISO with offset. */
export function transactionQuery(filters: TransactionFilters, timeZone: string): URLSearchParams {
  const params = new URLSearchParams();
  if (filters.type) params.set("type", filters.type);
  if (filters.from) params.set("from", zonedDayStart(filters.from, timeZone));
  if (filters.to) params.set("to", zonedDayEnd(filters.to, timeZone));
  return params;
}

export function transactionsCsvUrl(id: string, filters: TransactionFilters, timeZone: string): string {
  const qs = transactionQuery(filters, timeZone).toString();
  return `/api/portfolios/${id}/transactions.csv${qs ? `?${qs}` : ""}`;
}

/** Ledger movements, newest first, one page per `before_seq` cursor. */
export function useTransactions(id: string, filters: TransactionFilters, timeZone: string) {
  return useInfiniteQuery({
    queryKey: [...portfolioKey(id), "transactions", filters, timeZone],
    initialPageParam: null as number | null,
    queryFn: ({ pageParam }) => {
      const params = transactionQuery(filters, timeZone);
      params.set("limit", String(TX_PAGE_SIZE));
      if (pageParam != null) params.set("before_seq", String(pageParam));
      return apiFetch<TransactionPage>(`/api/portfolios/${id}/transactions?${params.toString()}`);
    },
    getNextPageParam: (last) => last.next_before_seq,
  });
}

function useInvalidatePortfolio(id?: string) {
  const qc = useQueryClient();
  return () => {
    void qc.invalidateQueries({ queryKey: id ? portfolioKey(id) : portfoliosKey });
    void qc.invalidateQueries({ queryKey: portfoliosKey, exact: true });
    void qc.invalidateQueries({ queryKey: allPortfoliosKey, exact: true });
    void qc.invalidateQueries({ queryKey: portfoliosWithArchivedKey });
    void qc.invalidateQueries({ queryKey: dashboardKey });
  };
}

/** Archive (`archive: true`) or restore a portfolio. */
export function useArchivePortfolio() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, archive }: { id: string; archive: boolean }) =>
      apiFetch<Portfolio>(`/api/portfolios/${id}/${archive ? "archive" : "unarchive"}`, { method: "POST" }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: portfoliosKey });
      void qc.invalidateQueries({ queryKey: portfoliosWithArchivedKey });
      void qc.invalidateQueries({ queryKey: dashboardKey });
    },
  });
}

export function useCreatePortfolio() {
  const invalidate = useInvalidatePortfolio();
  return useMutation({
    mutationFn: (body: PortfolioCreate) => apiFetch<Portfolio>("/api/portfolios", { method: "POST", body }),
    onSuccess: invalidate,
  });
}

export function usePatchPortfolio(id: string) {
  const invalidate = useInvalidatePortfolio(id);
  return useMutation({
    mutationFn: (body: PortfolioPatch) => apiFetch<Portfolio>(`/api/portfolios/${id}`, { method: "PATCH", body }),
    onSuccess: invalidate,
  });
}

export function useCancelOrder(portfolioId: string) {
  const qc = useQueryClient();
  const invalidate = useInvalidatePortfolio(portfolioId);
  return useMutation({
    mutationFn: (orderId: string) => apiFetch<Order>(`/api/orders/${orderId}/cancel`, { method: "POST" }),
    onSuccess: () => {
      invalidate();
      // revisione 15/12 (1·M2): a canceled stop leaves the protection of «Posizioni» and
      // «Ultimi eseguiti» too, not after their next poll
      void qc.invalidateQueries({ queryKey: openPositionsKey });
      void qc.invalidateQueries({ queryKey: recentExecutionsKey });
    },
  });
}

/** The pre-trade check of a manual order: nothing is stored. */
export function usePreviewOrder(portfolioId: string) {
  return useMutation({
    mutationFn: (body: OrderInput) => apiFetch<OrderPreview>(`/api/portfolios/${portfolioId}/orders/preview`, { method: "POST", body }),
  });
}

/** Places a manual order; the caller passes the Idempotency-Key of the previewed order. */
export function usePlaceOrder(portfolioId: string) {
  const invalidate = useInvalidatePortfolio(portfolioId);
  return useMutation({
    mutationFn: ({ body, key }: { body: OrderInput; key: string }) =>
      apiFetch<Order>(`/api/portfolios/${portfolioId}/orders`, { method: "POST", body, idempotencyKey: key }),
    gcTime: 0, // the variables may hold the TOTP code: never kept in the mutation cache
    // a refused order is stored too (rejected): reload the orders either way
    onSettled: invalidate,
  });
}

/** Deposit or withdrawal; the caller passes the Idempotency-Key of the open dialog. */
export function useCashMove(portfolioId: string, kind: "deposit" | "withdraw") {
  const invalidate = useInvalidatePortfolio(portfolioId);
  return useMutation({
    mutationFn: ({ body, key }: { body: CashMove; key: string }) =>
      apiFetch(`/api/portfolios/${portfolioId}/${kind}`, { method: "POST", body, idempotencyKey: key }),
    onSuccess: invalidate,
  });
}

/** A broker fee booked by hand (admin, audited); the caller passes the dialog's Idempotency-Key. */
export function useBrokerFee(portfolioId: string) {
  const invalidate = useInvalidatePortfolio(portfolioId);
  return useMutation({
    mutationFn: ({ body, key }: { body: BrokerFeeRequest; key: string }) =>
      apiFetch(`/api/portfolios/${portfolioId}/broker-fees`, { method: "POST", body, idempotencyKey: key }),
    onSuccess: invalidate,
  });
}

export function useResetPortfolio(portfolioId: string) {
  const invalidate = useInvalidatePortfolio(portfolioId);
  return useMutation({
    mutationFn: ({ body, key }: { body: ResetRequest; key: string }) =>
      apiFetch<ResetResult>(`/api/portfolios/${portfolioId}/reset`, { method: "POST", body, idempotencyKey: key }),
    onSuccess: invalidate,
  });
}

export function useReverseJournal(portfolioId: string) {
  const invalidate = useInvalidatePortfolio(portfolioId);
  return useMutation({
    mutationFn: ({ journalId, reason, key }: { journalId: string; reason: string; key: string }) =>
      apiFetch(`/api/journals/${journalId}/reverse`, { method: "POST", body: { reason }, idempotencyKey: key }),
    onSuccess: invalidate,
  });
}

/** crypto.randomUUID only exists in secure contexts; the plain-http local entry needs a fallback. */
export function newKey(): string {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
  const b = crypto.getRandomValues(new Uint8Array(16));
  b[6] = (b[6] & 0x0f) | 0x40;
  b[8] = (b[8] & 0x3f) | 0x80;
  const h = Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

/**
 * One Idempotency-Key per mount: mount a money dialog per opening, so every opening gets a
 * new key and retries inside the same opening reuse it.
 */
export function useIdempotencyKey(): string {
  const [key] = useState(newKey);
  return key;
}

function priceOf(quote: Record<string, unknown>): string | null {
  for (const field of ["last", "bid", "ask"]) {
    const v = quote[field];
    if (typeof v === "string" && v) return v;
  }
  return null;
}

/**
 * symbol → latest live price (last, else bid/ask) for `symbols`, from the WS quotes.
 * Prices received before `since` changes (e.g. the positions' dataUpdatedAt) are dropped,
 * so the server mark of a refetch is not hidden by an older live price.
 */
export function useLiveQuotes(symbols: string[], since = 0): Record<string, string> {
  const { socket } = useLiveSocket();
  const [state, setState] = useState<{ since: number; prices: Record<string, string> }>({ since, prices: {} });
  if (state.since !== since) setState({ since, prices: {} });
  const key = [...symbols].sort().join(",");
  useEffect(() => {
    if (!socket || !key) return;
    return socket.subscribeQuotes(key.split(","));
  }, [socket, key]);
  useLiveMessage("quote", (quote) => {
    const price = priceOf(quote);
    if (price && symbols.includes(quote.symbol)) {
      setState((prev) => (prev.since === since ? { since, prices: { ...prev.prices, [quote.symbol]: price } } : prev));
    }
  });
  return state.since === since ? state.prices : {};
}
