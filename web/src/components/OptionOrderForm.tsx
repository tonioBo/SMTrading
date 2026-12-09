import { useState } from "react";
import { toast } from "sonner";
import { newKey, usePlaceOrder, usePortfolios, usePreviewOrder } from "@/api/hooks/portfolios";
import type { OptionPick } from "@/api/optionsTypes";
import type { OrderInput, OrderPreview } from "@/api/types";
import { FormField, selectClass } from "@/components/FormField";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { normalizeAmount, toInputDecimal } from "@/lib/decimal";
import { errorMessage } from "@/lib/errors";
import { formatDate, formatMoney } from "@/lib/format";
import { optionFacts, toOptionQty } from "@/lib/options";

/** Above this spread (% of the mid) the form warns: the profile's default limit. */
const WIDE_SPREAD_PCT = 15;
export type OptionAction = "buy_to_open" | "sell_to_close";

function Row({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex justify-between gap-4 px-3 py-1.5">
      <dt className="text-muted">{label}</dt>
      <dd className="num text-right">{value}</dd>
    </div>
  );
}

function PortfolioOrder({ portfolioId, pick, action, limit, contracts, onClose }: { portfolioId: string; pick: OptionPick; action: OptionAction; limit: string; contracts: string; onClose: () => void }) {
  const preview = usePreviewOrder(portfolioId);
  const place = usePlaceOrder(portfolioId);
  const [previewed, setPreviewed] = useState<{ json: string; body: OrderInput; result: OrderPreview; key: string } | null>(null);
  const [error, setError] = useState<string | null>(null);

  function build(): OrderInput | string {
    const qty = toOptionQty(contracts);
    if (!qty) return "Inserisci un numero intero di contratti";
    const price = limit.trim() ? normalizeAmount(limit) : null;
    if (limit.trim() && (price === null || !/[1-9]/.test(price))) return "Prezzo limite non valido";
    if (action === "buy_to_open" && !price) return "Per aprire serve un prezzo limite";
    const body: OrderInput = { symbol: pick.symbol, side: action === "buy_to_open" ? "buy" : "sell", type: price ? "limit" : "market", tif: "day", qty };
    if (price) body.limit_price = price;
    return body;
  }
  const built = build();
  const json = typeof built === "string" ? null : JSON.stringify(built);
  const canSend = previewed !== null && previewed.result.ok && !previewed.result.real && previewed.json === json && !place.isPending;

  function runPreview() {
    if (typeof built === "string") {
      setError(built);
      return;
    }
    setError(null);
    place.reset();
    preview.mutate(built, { onSuccess: (result) => setPreviewed({ json: JSON.stringify(built), body: built, result, key: newKey() }) });
  }

  function send() {
    if (!previewed) return;
    place.mutate(
      { body: previewed.body, key: previewed.key },
      {
        onSuccess: () => {
          toast.success(`Ordine inviato: ${action === "buy_to_open" ? "acquisto" : "vendita"} ${pick.symbol}`);
          onClose();
        },
        onError: () => setPreviewed(null),
      },
    );
  }

  const serverError = place.error ?? preview.error;
  return (
    <>
      {previewed && !previewed.result.ok && (
        <p role="alert" className="text-sm text-loss">
          Ordine rifiutato: {previewed.result.message ?? previewed.result.code}
        </p>
      )}
      {previewed?.result.real && (
        <p role="alert" className="text-sm text-loss">
          Opzioni con denaro reale non disponibili
        </p>
      )}
      {previewed?.result.ok && previewed.result.estimated_fee && (
        <p className="text-sm text-muted">Commissioni stimate: {formatMoney(previewed.result.estimated_fee.amount, previewed.result.estimated_fee.currency)}</p>
      )}
      {(error || serverError) && (
        <p role="alert" className="text-sm text-loss">
          {error ?? errorMessage(serverError)}
        </p>
      )}
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onClose} disabled={place.isPending}>
          Annulla
        </Button>
        <Button type="button" variant="outline" onClick={runPreview} disabled={preview.isPending || place.isPending}>
          Anteprima
        </Button>
        <Button type="button" disabled={!canSend} onClick={send}>
          Invia
        </Button>
      </DialogFooter>
    </>
  );
}

/**
 * The order form's option mode (opened from the chain): contracts, action, limit (required to
 * open), the premium × 100 summary, maximum loss, breakeven, DTE, the wide-spread and
 * indicative-price warnings. The order goes to the ordinary order endpoint with
 * qty = contracts × 100 (`toOptionQty`), `day` only; `qty` is never shown.
 */
export function OptionOrderForm({ pick, initialAction, onClose }: { pick: OptionPick; initialAction: OptionAction; onClose: () => void }) {
  const portfolios = usePortfolios({ all: true });
  const allowed = (portfolios.data ?? []).filter((p) => p.options_enabled === true);
  const [portfolioId, setPortfolioId] = useState<string>("");
  const pid = portfolioId || allowed[0]?.id || "";
  const [action, setAction] = useState<OptionAction>(initialAction);
  const startPrice = initialAction === "buy_to_open" ? pick.ask : pick.bid;
  const [limit, setLimit] = useState(startPrice ? toInputDecimal(startPrice) : "");
  const [contracts, setContracts] = useState("1");
  const price = limit.trim() ? normalizeAmount(limit) : null;
  const n = Number(contracts);
  const facts = price && toOptionQty(contracts) ? optionFacts({ right: pick.right, strike: pick.strike, price, contracts: n }) : null;
  const wide = pick.spread_pct !== null && Number(pick.spread_pct) > WIDE_SPREAD_PCT;
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Ordine su opzione</DialogTitle>
          <DialogDescription>
            {pick.underlying} {pick.right} {toInputDecimal(pick.strike)} · scadenza {formatDate(pick.expiry)} ({pick.dte} giorni)
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          {portfolios.data && allowed.length === 0 ? (
            <p className="text-sm text-muted">Nessun portafoglio ammette le opzioni.</p>
          ) : (
            <FormField label="Portafoglio">
              <select className={selectClass} value={pid} onChange={(e) => setPortfolioId(e.target.value)}>
                {allowed.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </select>
            </FormField>
          )}
          <div className="grid grid-cols-2 gap-3">
            <FormField label="Azione">
              <select className={selectClass} value={action} onChange={(e) => setAction(e.target.value as OptionAction)}>
                <option value="buy_to_open">Acquisto per aprire</option>
                <option value="sell_to_close">Vendita per chiudere</option>
              </select>
            </FormField>
            <FormField label="Contratti" hint="1 contratto = 100 azioni">
              <Input inputMode="numeric" value={contracts} onChange={(e) => setContracts(e.target.value)} />
            </FormField>
          </div>
          <FormField label="Prezzo limite (per azione)" hint={action === "sell_to_close" ? "Vuoto: un limite al denaro attuale" : "Obbligatorio per aprire"}>
            <Input inputMode="decimal" value={limit} onChange={(e) => setLimit(e.target.value)} />
          </FormField>
          <dl aria-label="Riepilogo dell'opzione" className="divide-y divide-border rounded-md border border-border text-sm">
            {facts?.premium && <Row label="Premio totale" value={formatMoney(facts.premium, "USD")} />}
            {action === "buy_to_open" && facts?.maxLoss && <Row label="Perdita massima (commissioni a parte)" value={formatMoney(facts.maxLoss, "USD")} />}
            {action === "buy_to_open" && facts?.breakeven && <Row label="Pareggio a scadenza" value={formatMoney(facts.breakeven, "USD")} />}
            <Row label="Giorni alla scadenza" value={String(pick.dte)} />
          </dl>
          {wide && <p className="text-sm text-loss">Spread largo ({toInputDecimal(pick.spread_pct)} %): il prezzo può essere lontano dal valore.</p>}
          {pick.indicative && <p className="text-xs text-muted">Prezzi indicativi (feed gratuito di Alpaca): l'esecuzione simulata segue il libro di questo feed.</p>}
          {pid && <PortfolioOrder key={pid} portfolioId={pid} pick={pick} action={action} limit={limit} contracts={contracts} onClose={onClose} />}
        </div>
      </DialogContent>
    </Dialog>
  );
}
