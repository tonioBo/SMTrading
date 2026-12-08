import { ArrowDownToLine, ArrowUpFromLine, Receipt, RotateCcw } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { useBrokerFee, useCashMove, useIdempotencyKey, useResetPortfolio } from "@/api/hooks/portfolios";
import type { Portfolio } from "@/api/types";
import { AmountPreview } from "@/components/AmountPreview";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { FormField } from "@/components/FormField";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { AMBIGUOUS_AMOUNT_MESSAGE, amountError, normalizeAmount } from "@/lib/decimal";
import { errorField, errorMessage } from "@/lib/errors";
import { formatMoney } from "@/lib/format";

const CASH_MOVE = {
  deposit: { title: "Deposito", confirm: "Deposita", done: "Deposito registrato" },
  withdraw: { title: "Prelievo", confirm: "Preleva", done: "Prelievo registrato" },
} as const;

/** Mounted per opening: one Idempotency-Key per opening, reused by its retries. */
function CashMoveDialog({ portfolio, kind, onClose }: { portfolio: Portfolio; kind: "deposit" | "withdraw"; onClose: () => void }) {
  const text = CASH_MOVE[kind];
  const key = useIdempotencyKey();
  const move = useCashMove(portfolio.id, kind);
  const [amount, setAmount] = useState("");
  const [currency, setCurrency] = useState(portfolio.base_currency);
  const [reason, setReason] = useState("");
  const [invalid, setInvalid] = useState<string | null>(null);
  const serverField = errorField(move.error);
  const amountFieldError = invalid
    ? invalid
    : move.error && serverField === "amount"
      ? errorMessage(move.error)
      : null;

  return (
    <ConfirmDialog
      open
      onOpenChange={(o) => !o && onClose()}
      title={text.title}
      description={`Portafoglio ${portfolio.name}`}
      confirmLabel={text.confirm}
      pending={move.isPending}
      error={move.error && serverField !== "amount" ? errorMessage(move.error) : null}
      onConfirm={() => {
        const value = normalizeAmount(amount);
        const ok = value !== null && /[1-9]/.test(value);
        setInvalid(ok ? null : amountError(amount) === AMBIGUOUS_AMOUNT_MESSAGE ? AMBIGUOUS_AMOUNT_MESSAGE : "Inserisci un importo positivo");
        if (!ok) return;
        move.mutate(
          { body: { amount: value, currency: currency.trim().toUpperCase(), reason: reason.trim() || undefined }, key },
          {
            onSuccess: () => {
              toast.success(`${text.done}: ${formatMoney(value, currency.trim().toUpperCase())}`);
              onClose();
            },
          },
        );
      }}
    >
      <div className="grid gap-3 sm:grid-cols-2">
        <FormField label="Importo" error={amountFieldError} hint={<AmountPreview input={amount} currency={currency} />}>
          <Input
            value={amount}
            onChange={(e) => {
              setAmount(e.target.value);
              setInvalid(null);
            }} inputMode="decimal" placeholder="1000,00" autoFocus />
        </FormField>
        <FormField label="Valuta">
          <Input value={currency} onChange={(e) => setCurrency(e.target.value)} />
        </FormField>
        <div className="sm:col-span-2">
          <FormField label="Motivazione (facoltativa)">
            <Input value={reason} onChange={(e) => setReason(e.target.value)} />
          </FormField>
        </div>
      </div>
    </ConfirmDialog>
  );
}

/** The highest broker fee the server accepts (in the fee's currency). */
const MAX_BROKER_FEE = 50;

/** «Commissione del broker»: a fee the broker charged and the sync missed, booked as a cost
 * (FEE journal; converted from the base currency when that cash is short). A real-money
 * portfolio asks for the TOTP code. One Idempotency-Key per opening. */
function BrokerFeeDialog({ portfolio, onClose }: { portfolio: Portfolio; onClose: () => void }) {
  const key = useIdempotencyKey();
  const fee = useBrokerFee(portfolio.id);
  const real = Boolean(portfolio.live_state);
  const [amount, setAmount] = useState("");
  const [currency, setCurrency] = useState("USD");
  const [reason, setReason] = useState("");
  const [orderId, setOrderId] = useState("");
  const [totp, setTotp] = useState("");
  const [errors, setErrors] = useState<{ amount?: string; reason?: string; totp?: string }>({});
  const serverField = errorField(fee.error);
  const fieldError = (name: string, local?: string) =>
    local ?? (fee.error && serverField === name ? errorMessage(fee.error) : undefined);
  const shownFields = ["amount", "reason", "order_id", "totp"];

  return (
    <ConfirmDialog
      open
      onOpenChange={(o) => !o && onClose()}
      title="Commissione del broker"
      description={`Registra come costo una commissione che il broker ha addebitato e che la sincronizzazione non ha registrato (portafoglio ${portfolio.name}). Resta nei movimenti con la motivazione.`}
      confirmLabel="Registra commissione"
      pending={fee.isPending}
      error={fee.error && !shownFields.includes(serverField ?? "") ? errorMessage(fee.error) : null}
      onConfirm={() => {
        const value = normalizeAmount(amount);
        const positive = value !== null && /[1-9]/.test(value);
        const next = {
          amount: !positive
            ? amountError(amount) === AMBIGUOUS_AMOUNT_MESSAGE
              ? AMBIGUOUS_AMOUNT_MESSAGE
              : "Inserisci un importo positivo"
            : Number(value) > MAX_BROKER_FEE
              ? `Al massimo ${MAX_BROKER_FEE} per commissione`
              : undefined,
          reason: reason.trim() ? undefined : "La motivazione è obbligatoria",
          totp: real && !/^\d{6}$/.test(totp.trim()) ? "Inserisci il codice TOTP a 6 cifre" : undefined,
        };
        setErrors(next);
        if (next.amount || next.reason || next.totp) return;
        const ccy = currency.trim().toUpperCase();
        fee.mutate(
          {
            body: {
              amount: value!,
              currency: ccy,
              reason: reason.trim(),
              ...(orderId.trim() ? { order_id: orderId.trim() } : {}),
              ...(real ? { totp: totp.trim() } : {}),
            },
            key,
          },
          {
            onSuccess: () => {
              toast.success(`Commissione del broker registrata: ${formatMoney(value!, ccy)}`);
              onClose();
            },
          },
        );
      }}
    >
      <div className="grid gap-3 sm:grid-cols-2">
        <FormField label="Importo" error={fieldError("amount", errors.amount)} hint={<AmountPreview input={amount} currency={currency} />}>
          <Input
            value={amount}
            onChange={(e) => {
              setAmount(e.target.value);
              setErrors((x) => ({ ...x, amount: undefined }));
            }}
            inputMode="decimal"
            placeholder="1,00"
            autoFocus
          />
        </FormField>
        <FormField label="Valuta">
          <Input value={currency} onChange={(e) => setCurrency(e.target.value)} />
        </FormField>
        <div className="sm:col-span-2">
          <FormField label="Motivazione" error={fieldError("reason", errors.reason)}>
            <Input value={reason} onChange={(e) => setReason(e.target.value)} />
          </FormField>
        </div>
        <div className="sm:col-span-2">
          <FormField label="Ordine (facoltativo)" error={fieldError("order_id")} hint="L'id dell'ordine di questo portafoglio a cui appartiene la commissione">
            <Input value={orderId} onChange={(e) => setOrderId(e.target.value)} autoComplete="off" />
          </FormField>
        </div>
        {real && (
          <FormField label="Codice TOTP" error={fieldError("totp", errors.totp)} hint="Portafoglio con denaro reale: serve il codice">
            <Input value={totp} onChange={(e) => setTotp(e.target.value)} inputMode="numeric" autoComplete="one-time-code" maxLength={6} />
          </FormField>
        )}
      </div>
    </ConfirmDialog>
  );
}

function ResetDialog({ portfolio, onClose }: { portfolio: Portfolio; onClose: () => void }) {
  const key = useIdempotencyKey();
  const reset = useResetPortfolio(portfolio.id);
  const [cash, setCash] = useState("");
  const [currency, setCurrency] = useState(portfolio.base_currency);
  const [reason, setReason] = useState("");
  const [confirmName, setConfirmName] = useState("");
  const [errors, setErrors] = useState<{ cash?: string; reason?: string }>({});

  return (
    <ConfirmDialog
      open
      onOpenChange={(o) => !o && onClose()}
      title="Reset del portafoglio"
      description="Annulla gli ordini aperti, chiude tutte le posizioni a mercato, azzera i saldi e deposita il nuovo capitale. Non si può annullare."
      confirmLabel="Esegui reset"
      destructive
      pending={reset.isPending}
      confirmDisabled={confirmName !== portfolio.name}
      error={reset.error ? errorMessage(reset.error) : null}
      onConfirm={() => {
        const value = normalizeAmount(cash);
        const next = {
          cash: value === null ? (amountError(cash) ?? undefined) : undefined,
          reason: reason.trim() ? undefined : "La motivazione è obbligatoria",
        };
        setErrors(next);
        if (next.cash || next.reason) return;
        reset.mutate(
          { body: { new_cash: value!, currency: currency.trim().toUpperCase(), reason: reason.trim() }, key },
          {
            onSuccess: (res) => {
              toast.success(
                `Reset eseguito: ${res.canceled_orders} ordini annullati, ${res.closing_orders.length} posizioni chiuse`,
              );
              onClose();
            },
          },
        );
      }}
    >
      <div className="grid gap-3 sm:grid-cols-2">
        <FormField label="Nuovo capitale" error={errors.cash} hint={<AmountPreview input={cash} currency={currency} />}>
          <Input
            value={cash}
            onChange={(e) => {
              setCash(e.target.value);
              setErrors((x) => ({ ...x, cash: undefined }));
            }} inputMode="decimal" placeholder="10000,00" autoFocus />
        </FormField>
        <FormField label="Valuta">
          <Input value={currency} onChange={(e) => setCurrency(e.target.value)} />
        </FormField>
        <div className="sm:col-span-2">
          <FormField label="Motivazione" error={errors.reason}>
            <Input value={reason} onChange={(e) => setReason(e.target.value)} />
          </FormField>
        </div>
        <div className="sm:col-span-2">
          <FormField label={`Scrivi «${portfolio.name}» per confermare`}>
            <Input value={confirmName} onChange={(e) => setConfirmName(e.target.value)} autoComplete="off" />
          </FormField>
        </div>
      </div>
    </ConfirmDialog>
  );
}

type Dialog = "deposit" | "withdraw" | "reset" | "broker-fee" | null;

export function Operations({ portfolio }: { portfolio: Portfolio }) {
  const [dialog, setDialog] = useState<Dialog>(null);
  const close = () => setDialog(null);

  return (
    <div className="grid gap-4 md:grid-cols-3">
      <Card>
        <CardHeader>
          <CardTitle>Deposito</CardTitle>
        </CardHeader>
        <CardContent className="space-y-3 text-sm text-muted">
          <p>Aggiunge liquidità al portafoglio.</p>
          <Button onClick={() => setDialog("deposit")}>
            <ArrowDownToLine />
            Nuovo deposito
          </Button>
        </CardContent>
      </Card>
      <Card>
        <CardHeader>
          <CardTitle>Prelievo</CardTitle>
        </CardHeader>
        <CardContent className="space-y-3 text-sm text-muted">
          <p>Ritira liquidità dal portafoglio.</p>
          <Button variant="outline" onClick={() => setDialog("withdraw")}>
            <ArrowUpFromLine />
            Nuovo prelievo
          </Button>
        </CardContent>
      </Card>
      <Card>
        <CardHeader>
          <CardTitle>Reset</CardTitle>
        </CardHeader>
        <CardContent className="space-y-3 text-sm text-muted">
          <p>Chiude tutto e riparte da un nuovo capitale.</p>
          <Button variant="destructive" onClick={() => setDialog("reset")}>
            <RotateCcw />
            Reset portafoglio
          </Button>
        </CardContent>
      </Card>
      <Card>
        <CardHeader>
          <CardTitle>Commissione del broker</CardTitle>
        </CardHeader>
        <CardContent className="space-y-3 text-sm text-muted">
          <p>Registra una commissione addebitata dal broker e mancata nella sincronizzazione.</p>
          <Button variant="outline" onClick={() => setDialog("broker-fee")}>
            <Receipt />
            Registra commissione
          </Button>
        </CardContent>
      </Card>
      {dialog === "broker-fee" && <BrokerFeeDialog portfolio={portfolio} onClose={close} />}
      {(dialog === "deposit" || dialog === "withdraw") && <CashMoveDialog portfolio={portfolio} kind={dialog} onClose={close} />}
      {dialog === "reset" && <ResetDialog portfolio={portfolio} onClose={close} />}
    </div>
  );
}
