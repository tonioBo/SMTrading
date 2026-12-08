import { useState } from "react";
import { useOptionChain, useOptionExpirations } from "@/api/hooks/options";
import type { OptionChainRow, OptionPick, OptionSide } from "@/api/optionsTypes";
import { FormField, selectClass } from "@/components/FormField";
import { OptionOrderForm, type OptionAction } from "@/components/OptionOrderForm";
import { toInputDecimal } from "@/lib/decimal";
import { errorMessage } from "@/lib/errors";
import { formatDate } from "@/lib/format";
import { cn } from "@/lib/utils";

const fmt = (v: string | null) => (v === null ? "—" : toInputDecimal(v));

function Cell({ side, right, strike, onPick }: { side: OptionSide | null; right: "call" | "put"; strike: string; onPick: (s: OptionSide, action: OptionAction) => void }) {
  if (!side) return <td colSpan={2} className="px-2 py-1 text-center text-muted" data-testid={`${right}-side`} data-itm="false">—</td>;
  const open = side.standard && side.tradable && side.ask !== null;
  return (
    <td colSpan={2} className={cn("px-2 py-1", side.itm && "bg-accent/10")} data-testid={`${right}-side`} data-itm={side.itm ? "true" : "false"}>
      <div className="flex justify-between gap-2 num">
        <button type="button" className="hover:underline" disabled={side.bid === null} aria-label={`Vendi ${right} ${fmt(strike)} a ${fmt(side.bid)}`} onClick={() => onPick(side, "sell_to_close")}>
          {fmt(side.bid)}
        </button>
        <button type="button" className="font-medium hover:underline" disabled={!open} aria-label={`Compra ${right} ${fmt(strike)} a ${fmt(side.ask)}`} onClick={() => onPick(side, "buy_to_open")}>
          {fmt(side.ask)}
        </button>
      </div>
    </td>
  );
}

/**
 * The option chain of a US stock/ETF (the instrument sheet's «Opzioni» section, only with
 * the options switch on): calls | strike | puts, the in-the-money side highlighted. A click
 * on an ask opens the order form's option mode (buy to open, limit pre-filled at the ask);
 * a click on a bid, a sell to close at the bid.
 */
export function OptionChain({ underlying }: { underlying: string }) {
  const exp = useOptionExpirations(underlying);
  const [expiry, setExpiry] = useState<string | null>(null);
  const chosen = expiry ?? exp.data?.expirations[0]?.date ?? null;
  const chain = useOptionChain(underlying, chosen);
  const [picked, setPicked] = useState<{ pick: OptionPick; action: OptionAction } | null>(null);

  function onPick(row: OptionChainRow, right: "call" | "put", side: OptionSide, action: OptionAction) {
    const c = chain.data;
    if (!c) return;
    setPicked({
      action,
      pick: { symbol: side.symbol, underlying: c.underlying, right, strike: row.strike, expiry: c.expiry, dte: c.dte, bid: side.bid, ask: side.ask, spread_pct: side.spread_pct, indicative: side.indicative },
    });
  }

  if (exp.isError) return <p className="text-sm text-loss">{errorMessage(exp.error)}</p>;
  if (exp.data && exp.data.expirations.length === 0) return <p className="text-sm text-muted">Nessuna scadenza nei prossimi mesi</p>;
  return (
    <div className="space-y-2">
      {exp.data && (
        <div className="w-60">
          <FormField label="Scadenza">
            <select className={selectClass} value={chosen ?? ""} onChange={(e) => setExpiry(e.target.value)}>
              {exp.data.expirations.map((e) => (
                <option key={e.date} value={e.date}>
                  {formatDate(e.date)} ({e.dte} giorni)
                </option>
              ))}
            </select>
          </FormField>
        </div>
      )}
      {chain.isError && <p className="text-sm text-loss">{errorMessage(chain.error)}</p>}
      {chain.data && (
        <>
          <table aria-label={`Catena delle opzioni ${underlying}`} className="w-full text-sm">
            <thead>
              <tr className="text-muted">
                <th className="px-2 text-left font-normal">Call denaro</th>
                <th className="px-2 text-right font-normal">Call lettera</th>
                <th className="px-2 text-center font-medium">Strike</th>
                <th className="px-2 text-left font-normal">Put denaro</th>
                <th className="px-2 text-right font-normal">Put lettera</th>
              </tr>
            </thead>
            <tbody>
              {chain.data.rows.map((r) => (
                <tr key={r.strike} aria-label={`Strike ${fmt(r.strike)}`} className="border-t border-border">
                  <Cell side={r.call} right="call" strike={r.strike} onPick={(s, a) => onPick(r, "call", s, a)} />
                  <td className="num px-2 text-center font-medium">{fmt(r.strike)}</td>
                  <Cell side={r.put} right="put" strike={r.strike} onPick={(s, a) => onPick(r, "put", s, a)} />
                </tr>
              ))}
            </tbody>
          </table>
          <p className="text-xs text-muted">
            Prezzi per azione (1 contratto = 100 azioni){chain.data.spot ? ` · sottostante ${fmt(chain.data.spot)}` : ""}
            {chain.data.indicative ? " · prezzi indicativi (feed gratuito)" : ""}
          </p>
        </>
      )}
      {picked && <OptionOrderForm pick={picked.pick} initialAction={picked.action} onClose={() => setPicked(null)} />}
    </div>
  );
}
