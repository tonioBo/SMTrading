import { ArrowDown, ArrowUp, ArrowUpDown, Search, X } from "lucide-react";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { LIST_PAGE, useFacets, useInstrumentList, usePageDayChanges } from "@/api/hooks/marketsExplore";
import type { InstrumentRow, InstrumentSort, LiquidityBand, QuickFilter } from "@/api/marketsTypes";
import type { AssetClass } from "@/api/types";
import { selectClass } from "@/components/FormField";
import { Pct } from "@/components/Pct";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { FavoriteStar } from "@/components/markets/FavoriteStar";
import { INDEX_LABELS, LIQUIDITY_LABELS, QUICK_LABELS, UNSECTORED, marketLabel } from "@/components/markets/labels";
import { ASSET_CLASS_LABELS } from "@/lib/labels";
import { formatCompact, formatPrice, formatQty } from "@/lib/format";
import type { MarketsPrefs } from "@/lib/marketsPrefs";
import { cn } from "@/lib/utils";

const ASSET_CLASSES: AssetClass[] = ["us_equity", "eu_equity", "crypto", "forex"];
const BANDS: LiquidityBand[] = ["high", "mid", "low", "none"];
/** an integer with the portal's thousands separator ("4.800") */
const int = (n: number) => formatQty(String(n));
/** columns sorted from the highest value down on their first click */
const DESC_FIRST: InstrumentSort[] = ["liquidity", "change", "chg_1w", "chg_1m", "chg_ytd", "close", "created_at"];
const FILTER_KEYS = ["asset_class", "market", "country", "sector", "index", "currency", "liquidity", "quick"] as const;

function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

function SortHeader({ label, k, prefs, onSort, className, title }: { label: string; k: InstrumentSort; prefs: MarketsPrefs; onSort: (k: InstrumentSort) => void; className?: string; title?: string }) {
  const active = prefs.sort === k ? prefs.dir : null;
  const right = className?.includes("text-right");
  return (
    <TableHead className={cn("sticky top-0 z-10 bg-card whitespace-nowrap shadow-[inset_0_-1px_0_rgb(var(--border))]", className)} aria-sort={active ? (active === "asc" ? "ascending" : "descending") : undefined}>
      <button type="button" title={title} onClick={() => onSort(k)} className={cn("inline-flex items-center gap-1 hover:text-fg", active && "text-fg", right && "flex-row-reverse")}>
        {label}
        {active === "asc" ? <ArrowUp className="h-3 w-3" /> : active === "desc" ? <ArrowDown className="h-3 w-3" /> : <ArrowUpDown className="h-3 w-3 opacity-30" aria-hidden />}
      </button>
    </TableHead>
  );
}

function PlainHeader({ children, className }: { children?: ReactNode; className?: string }) {
  return <TableHead className={cn("sticky top-0 z-10 bg-card whitespace-nowrap shadow-[inset_0_-1px_0_rgb(var(--border))]", className)}>{children}</TableHead>;
}

const BAND_DOT: Record<LiquidityBand, string> = { high: "bg-gain", mid: "bg-accent", low: "bg-warn", none: "bg-muted/40" };

function Liquidity({ row }: { row: InstrumentRow }) {
  const m = row.metrics;
  if (!m?.turnover) return <span className="num text-muted">—</span>;
  return (
    <span className="num inline-flex items-center justify-end gap-1.5 whitespace-nowrap" title={`Liquidità ${LIQUIDITY_LABELS[m.liquidity].toLowerCase()}: scambi medi al giorno (20 sedute)`}>
      {formatCompact(m.turnover, row.currency)}
      <span className={cn("inline-block h-2 w-2 rounded-full", BAND_DOT[m.liquidity])} aria-hidden />
    </span>
  );
}

function SkeletonRows({ cols }: { cols: number }) {
  return (
    <>
      {Array.from({ length: 8 }, (_, r) => (
        <TableRow key={r} aria-hidden>
          {Array.from({ length: cols }, (_, c) => (
            <TableCell key={c}>
              <div className="h-4 animate-pulse rounded bg-border/60" style={{ width: c === 1 ? "70%" : "50%" }} />
            </TableCell>
          ))}
        </TableRow>
      ))}
    </>
  );
}

export interface ExploreProps {
  prefs: MarketsPrefs;
  setPrefs: (p: Partial<MarketsPrefs>) => void;
  onOpen: (symbol: string) => void;
  /** tradable markets (the filter's fallback before the facets) */
  markets: string[];
  /** who follows each symbol (stream status) */
  followedBy: (symbol: string) => ReactNode;
  /** origin of an instrument (catalog, manual, auto) */
  origin: (row: InstrumentRow) => ReactNode;
  /** the row's action (admins: follow / unfollow), null for none */
  action?: (row: InstrumentRow) => ReactNode;
}

/**
 * «Esplora»: the whole catalog searched, filtered and sorted on the server, one page of
 * LIST_PAGE rows at a time. Each row carries its figures at the last close (database
 * only); the visible page's prices and today's changes come from one batch request
 * cached on the server — never the whole catalog.
 */
export function ExploreInstruments({ prefs, setPrefs, onOpen, markets, followedBy, origin, action }: ExploreProps) {
  const [query, setQuery] = useState("");
  const [offset, setOffset] = useState(0);
  const facets = useFacets();
  const debounced = useDebounced(query.trim(), 200);
  const list = useInstrumentList({
    query: debounced,
    asset_class: prefs.asset_class,
    market: prefs.market,
    sector: prefs.sector,
    index: prefs.index,
    country: prefs.country,
    currency: prefs.currency,
    liquidity: prefs.liquidity,
    quick: prefs.quick,
    sort: prefs.sort,
    dir: prefs.dir,
    offset,
  });
  const { data, isLoading, isError, isFetching } = list;
  const rows = useMemo(() => data?.items ?? [], [data]);
  const symbols = useMemo(() => rows.map((i) => i.symbol), [rows]);
  const changes = usePageDayChanges(symbols);
  const total = data?.total ?? 0;
  const filter = (patch: Partial<MarketsPrefs>) => {
    setPrefs(patch);
    setOffset(0);
  };
  const onSort = (k: InstrumentSort) => {
    setOffset(0);
    setPrefs(prefs.sort !== k ? { sort: k, dir: DESC_FIRST.includes(k) ? "desc" : "asc" } : { dir: prefs.dir === "asc" ? "desc" : "asc" });
  };
  const active = FILTER_KEYS.filter((k) => prefs[k]).length;
  const marketOptions = facets.data?.markets?.map((m) => m.code) ?? markets;
  const count = (n: number | undefined) => (n != null ? ` (${int(n)})` : "");
  const price = (r: InstrumentRow) => changes.data?.[r.symbol]?.last ?? r.metrics?.close ?? null;
  const today = (r: InstrumentRow) => changes.data?.[r.symbol]?.change_pct ?? r.metrics?.chg_1d ?? null;
  const live = (r: InstrumentRow) => changes.data?.[r.symbol] != null;
  const COLS = 11;

  return (
    <div className="space-y-3">
      <div className="relative">
        <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted" aria-hidden />
        <Input
          aria-label="Cerca strumento"
          placeholder={`Cerca tra ${facets.data?.total ? int(facets.data.total) : "tutti gli"} strumenti per simbolo o nome`}
          className="h-10 pl-9 pr-9"
          value={query}
          onChange={(e) => {
            setQuery(e.target.value);
            setOffset(0);
          }}
        />
        {query && (
          <button type="button" aria-label="Svuota la ricerca" className="absolute right-2 top-1/2 -translate-y-1/2 rounded p-1 text-muted hover:text-fg" onClick={() => setQuery("")}>
            <X className="h-4 w-4" />
          </button>
        )}
      </div>

      <div className="-mx-1 flex gap-1.5 overflow-x-auto px-1 pb-1 sm:flex-wrap" role="group" aria-label="Filtri rapidi">
        {(Object.keys(QUICK_LABELS) as QuickFilter[]).map((q) => (
          <Button key={q} type="button" size="sm" className="shrink-0 rounded-full" variant={prefs.quick === q ? "default" : "outline"} aria-pressed={prefs.quick === q} onClick={() => filter({ quick: prefs.quick === q ? "" : q })}>
            {QUICK_LABELS[q]}
          </Button>
        ))}
      </div>

      <div className="grid grid-cols-2 gap-2 md:grid-cols-4 xl:grid-cols-7">
        <select aria-label="Filtra per classe" className={selectClass} value={prefs.asset_class} onChange={(e) => filter({ asset_class: e.target.value as AssetClass | "" })}>
          <option value="">Tutte le classi</option>
          {ASSET_CLASSES.map((c) => (
            <option key={c} value={c}>
              {(ASSET_CLASS_LABELS[c] ?? c) + count(facets.data?.asset_classes?.find((x) => x.code === c)?.count)}
            </option>
          ))}
        </select>
        <select aria-label="Filtra per paese" className={selectClass} value={prefs.country} onChange={(e) => filter({ country: e.target.value })}>
          <option value="">Tutti i paesi</option>
          {(facets.data?.countries ?? []).map((c) => (
            <option key={c.code} value={c.code}>
              {c.label + count(c.count)}
            </option>
          ))}
        </select>
        <select aria-label="Filtra per mercato" className={selectClass} value={prefs.market} onChange={(e) => filter({ market: e.target.value })}>
          <option value="">Tutti i mercati</option>
          {marketOptions.map((m) => (
            <option key={m} value={m}>
              {marketLabel(m) + count(facets.data?.markets?.find((x) => x.code === m)?.count)}
            </option>
          ))}
        </select>
        <select aria-label="Filtra per settore" className={selectClass} value={prefs.sector} onChange={(e) => filter({ sector: e.target.value })}>
          <option value="">Tutti i settori</option>
          {(facets.data?.sectors ?? []).map((x) => (
            <option key={x.sector} value={x.sector}>
              {x.sector + count(x.count)}
            </option>
          ))}
          <option value={UNSECTORED}>{UNSECTORED}</option>
        </select>
        <select aria-label="Filtra per indice" className={selectClass} value={prefs.index} onChange={(e) => filter({ index: e.target.value })}>
          <option value="">Tutti gli indici</option>
          {(facets.data?.indices ?? Object.entries(INDEX_LABELS).map(([code, label]) => ({ code, label, count: undefined }))).map((x) => (
            <option key={x.code} value={x.code}>
              {x.label + count(x.count)}
            </option>
          ))}
        </select>
        <select aria-label="Filtra per valuta" className={selectClass} value={prefs.currency} onChange={(e) => filter({ currency: e.target.value })}>
          <option value="">Tutte le valute</option>
          {(facets.data?.currencies ?? []).map((c) => (
            <option key={c.code} value={c.code}>
              {c.code + count(c.count)}
            </option>
          ))}
        </select>
        <select aria-label="Filtra per liquidità" className={selectClass} value={prefs.liquidity} onChange={(e) => filter({ liquidity: e.target.value as LiquidityBand | "" })}>
          <option value="">Ogni liquidità</option>
          {BANDS.map((b) => {
            const f = facets.data?.liquidity?.find((x) => x.code === b);
            return (
              <option key={b} value={b}>
                {(f?.label ?? LIQUIDITY_LABELS[b]) + count(f?.count)}
              </option>
            );
          })}
        </select>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
        <p className="text-muted" role="status" aria-live="polite">
          {isLoading && !data ? "Caricamento…" : `${int(total)} strument${total === 1 ? "o" : "i"}${debounced ? ` per «${debounced}»` : ""}`}
          {isFetching && data ? " · aggiornamento…" : ""}
        </p>
        {active > 0 && (
          <Button type="button" size="sm" variant="outline" onClick={() => filter({ asset_class: "", market: "", country: "", sector: "", index: "", currency: "", liquidity: "", quick: "" })}>
            Azzera filtri ({active})
          </Button>
        )}
      </div>
      {isError && <p className="text-loss">Impossibile caricare gli strumenti</p>}

      <div className={cn("max-h-[min(70vh,46rem)] overflow-auto rounded-md border border-border transition-opacity", isFetching && data && "opacity-70")}>
        <table className="w-full caption-bottom text-sm" aria-label="Strumenti" aria-busy={isLoading || undefined}>
          <TableHeader>
            <TableRow className="hover:bg-transparent">
              <SortHeader label="Simbolo" k="symbol" prefs={prefs} onSort={onSort} />
              <SortHeader label="Nome" k="name" prefs={prefs} onSort={onSort} className="hidden sm:table-cell" />
              <SortHeader label="Mercato" k="market" prefs={prefs} onSort={onSort} className="hidden lg:table-cell" />
              <SortHeader label="Prezzo" k="close" prefs={prefs} onSort={onSort} className="text-right" title="Ordina per prezzo all'ultima chiusura" />
              <SortHeader label="Var." k="change" prefs={prefs} onSort={onSort} className="text-right" title="Ordina per variazione all'ultima chiusura" />
              <SortHeader label="1 sett." k="chg_1w" prefs={prefs} onSort={onSort} className="hidden text-right xl:table-cell" />
              <SortHeader label="1 mese" k="chg_1m" prefs={prefs} onSort={onSort} className="hidden text-right xl:table-cell" />
              <SortHeader label="Da inizio anno" k="chg_ytd" prefs={prefs} onSort={onSort} className="hidden text-right lg:table-cell" />
              <SortHeader label="Liquidità" k="liquidity" prefs={prefs} onSort={onSort} className="hidden text-right md:table-cell" title="Scambi medi al giorno (20 sedute), nella valuta dello strumento" />
              <SortHeader label="Origine" k="created_at" prefs={prefs} onSort={onSort} className="hidden 2xl:table-cell" />
              <PlainHeader className="w-px" />
            </TableRow>
          </TableHeader>
          <TableBody>
            {isLoading && !data ? (
              <SkeletonRows cols={COLS} />
            ) : rows.length === 0 ? (
              <TableRow>
                <TableCell colSpan={COLS} className="py-10 text-center text-muted">
                  Nessuno strumento trovato{active > 0 || debounced ? ": prova a togliere qualche filtro" : ""}
                </TableCell>
              </TableRow>
            ) : (
              rows.map((i) => {
                const p = price(i);
                return (
                  <TableRow key={i.symbol}>
                    <TableCell className="max-w-[11rem] py-1.5">
                      <span className="flex items-center gap-0.5">
                        <FavoriteStar symbol={i.symbol} className="-ml-1.5" />
                        <button type="button" className="num font-medium hover:underline" aria-label={`Scheda ${i.symbol}`} onClick={() => onOpen(i.symbol)}>
                          {i.symbol}
                        </button>
                      </span>
                      <span className="block truncate pl-6 text-xs text-muted sm:hidden">{i.name}</span>
                    </TableCell>
                    <TableCell className="hidden max-w-[16rem] py-1.5 sm:table-cell">
                      <span className="block truncate">{i.name}</span>
                      <span className="block truncate text-xs text-muted">
                        {[i.sector, ...(i.indices ?? []).map((c) => INDEX_LABELS[c] ?? c)].filter(Boolean).join(" · ") || (ASSET_CLASS_LABELS[i.asset_class] ?? i.asset_class)}
                      </span>
                    </TableCell>
                    <TableCell className="hidden py-1.5 lg:table-cell">
                      <span className="block whitespace-nowrap">{marketLabel(i.market)}</span>
                      <span className="block text-xs text-muted">{i.currency}</span>
                    </TableCell>
                    <TableCell className="num py-1.5 text-right" title={p && !live(i) && i.metrics ? "Prezzo all'ultima chiusura" : undefined}>
                      {p ? formatPrice(p) : "—"}
                    </TableCell>
                    <TableCell className="py-1.5 text-right">
                      <Pct value={today(i)} tone />
                    </TableCell>
                    <TableCell className="hidden py-1.5 text-right xl:table-cell">
                      <Pct value={i.metrics?.chg_1w} tone />
                    </TableCell>
                    <TableCell className="hidden py-1.5 text-right xl:table-cell">
                      <Pct value={i.metrics?.chg_1m} tone />
                    </TableCell>
                    <TableCell className="hidden py-1.5 text-right lg:table-cell">
                      <Pct value={i.metrics?.chg_ytd} tone />
                    </TableCell>
                    <TableCell className="hidden py-1.5 text-right md:table-cell">
                      <Liquidity row={i} />
                    </TableCell>
                    <TableCell className="hidden py-1.5 2xl:table-cell">
                      <span className="block text-xs">{origin(i)}</span>
                      <span className="block text-xs text-muted">{followedBy(i.symbol)}</span>
                    </TableCell>
                    <TableCell className="py-1.5 text-right">{action?.(i)}</TableCell>
                  </TableRow>
                );
              })
            )}
          </TableBody>
        </table>
      </div>
      <p className="text-xs text-muted">
        Prezzo e variazione della pagina aggiornati ogni 5 minuti (senza dato del giorno: l&apos;ultima chiusura). Gli ordinamenti per prezzo, variazione e liquidità usano l&apos;ultima chiusura.
      </p>
      {total > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-muted">
          <span className="num">
            {int(offset + 1)}–{int(Math.min(offset + LIST_PAGE, total))} di {int(total)}
          </span>
          <div className="flex gap-2">
            <Button type="button" size="sm" variant="outline" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - LIST_PAGE))}>
              Precedenti
            </Button>
            <Button type="button" size="sm" variant="outline" disabled={offset + LIST_PAGE >= total} onClick={() => setOffset(offset + LIST_PAGE)}>
              Successivi
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
