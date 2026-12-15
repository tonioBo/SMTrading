/**
 * «Movimenti dei conti reali» (Matteo, 10/12): the money moved on the real accounts as the worker reads it (Alpaca's
 * deposits, withdrawals, interest and dividends; eToro's cash changes no trade explains), with what happened to each
 * one in our ledger. Admins register or ignore the ones still to register and set the three switches; viewers read.
 * A movement that changes an account by 10 % or more opens a Paperclip issue to the CEO: its identifier is on the row.
 */
import { Banknote } from "lucide-react";
import { useState, type ChangeEvent } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { useIsAdmin } from "@/api/hooks/auth";
import {
  useCashMovements,
  useCashMovementsStatus,
  useIgnoreCashMovement,
  useRegisterCashMovement,
  useSaveCashMovementSettings,
} from "@/api/hooks/cashMovements";
import { newKey } from "@/api/hooks/portfolios";
import type {
  CashMovement,
  CashMovementAccount,
  CashMovementFilters,
  CashMovementSettings,
  CashMovementStatus,
} from "@/api/types";
import { AdminOnly } from "@/components/AdminOnly";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { DataTable, type Column } from "@/components/DataTable";
import { selectClass } from "@/components/FormField";
import { PageHeader } from "@/components/PageHeader";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { errorMessage } from "@/lib/errors";
import { formatDate, formatDateTime, formatSignedMoney } from "@/lib/format";

const CATEGORY_LABEL: Record<string, string> = {
  versamento: "Versamento",
  prelievo: "Prelievo",
  interessi: "Interessi",
  dividendo: "Dividendo",
  non_spiegato: "Non spiegato",
};

const STATUS_LABEL: Record<CashMovementStatus, string> = {
  registrato: "Registrato automaticamente",
  abbinato: "Abbinato a una registrazione",
  solo_avviso: "Solo avviso",
  da_registrare: "Da registrare",
  ignorato: "Ignorato",
};

const STATUS_TONE: Record<CashMovementStatus, string> = {
  registrato: "text-gain",
  abbinato: "text-gain",
  solo_avviso: "text-muted",
  da_registrare: "text-warn",
  ignorato: "text-muted",
};

const NO_FILTERS: CashMovementFilters = { link_id: "", category: "" };

function StatusCell({ row }: { row: CashMovement }) {
  return (
    <div className="space-y-0.5">
      <span className={STATUS_TONE[row.status]}>{STATUS_LABEL[row.status] ?? row.status}</span>
      {row.journal_id && row.portfolio_id && (
        <Link className="block text-xs underline" to={`/portafogli/${row.portfolio_id}`}>
          {row.portfolio_name ?? "portafoglio"}: vedi la registrazione
        </Link>
      )}
      {row.note && <span className="block text-xs text-muted">{row.note}</span>}
      <CeoLine row={row} />
    </div>
  );
}

/** The CEO's Paperclip issue of a movement that changed the account by 10 % or more. */
function CeoLine({ row }: { row: CashMovement }) {
  if (row.ceo_issue_identifier) return <span className="block text-xs">CEO avvisato: {row.ceo_issue_identifier}</span>;
  if (row.ceo_status === "da_avvisare") return <span className="block text-xs text-warn">CEO da avvisare</span>;
  if (row.ceo_status === "non_inviato")
    return <span className="block text-xs text-loss">CEO non avvisato{row.ceo_error ? `: ${row.ceo_error}` : ""}</span>;
  return null;
}

/** «Registra»: one dialog per opening (its own Idempotency-Key). */
function RegisterDialog({ row, account, onClose }: { row: CashMovement; account?: CashMovementAccount; onClose: () => void }) {
  const [key] = useState(newKey);
  const portfolios = account?.portfolios ?? [];
  const [portfolioId, setPortfolioId] = useState(portfolios.length === 1 ? portfolios[0].id : "");
  const register = useRegisterCashMovement();
  const incoming = !row.amount.startsWith("-");
  const as =
    row.category === "interessi" ? "interessi" : row.category === "dividendo" ? "dividendo" : incoming ? "versamento" : "prelievo";
  return (
    <ConfirmDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title="Registrare il movimento?"
      description={`${CATEGORY_LABEL[row.category]} di ${formatSignedMoney(row.amount, row.currency)} del ${formatDate(row.day)} sul conto «${row.link_name}»: lo registro come ${as} nel portafoglio scelto, una volta sola.`}
      confirmLabel="Registra"
      pending={register.isPending}
      confirmDisabled={!portfolioId}
      error={register.error ? errorMessage(register.error, "Registrazione non riuscita") : null}
      onConfirm={() =>
        register.mutate(
          { id: row.id, portfolioId, key },
          {
            onSuccess: () => {
              toast.success("Movimento registrato");
              onClose();
            },
          },
        )
      }
    >
      <div className="space-y-1">
        <Label htmlFor="register-portfolio">Portafoglio</Label>
        <select
          id="register-portfolio"
          className={`${selectClass} w-full`}
          value={portfolioId}
          onChange={(e) => setPortfolioId(e.target.value)}
        >
          <option value="">Scegli…</option>
          {portfolios.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </select>
      </div>
    </ConfirmDialog>
  );
}

function IgnoreDialog({ row, onClose }: { row: CashMovement; onClose: () => void }) {
  const [reason, setReason] = useState("");
  const ignore = useIgnoreCashMovement();
  return (
    <ConfirmDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title="Ignorare il movimento?"
      description={`${CATEGORY_LABEL[row.category]} di ${formatSignedMoney(row.amount, row.currency)} del ${formatDate(row.day)}: non viene registrato. Scrivi il motivo.`}
      confirmLabel="Ignora"
      pending={ignore.isPending}
      confirmDisabled={!reason.trim()}
      error={ignore.error ? errorMessage(ignore.error, "Non riuscito") : null}
      onConfirm={() =>
        ignore.mutate(
          { id: row.id, reason: reason.trim() },
          {
            onSuccess: () => {
              toast.success("Movimento ignorato");
              onClose();
            },
          },
        )
      }
    >
      <div className="space-y-1">
        <Label htmlFor="ignore-reason">Motivo</Label>
        <textarea
          id="ignore-reason"
          maxLength={300}
          className="min-h-20 w-full rounded-md border border-border bg-transparent p-2 text-sm"
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />
      </div>
    </ConfirmDialog>
  );
}

function Settings() {
  const status = useCashMovementsStatus();
  const save = useSaveCashMovementSettings();
  // revisione 15/12 (2·I2): switching it on writes in the real accounts' ledger by itself
  const [confirmAuto, setConfirmAuto] = useState(false);
  const s = status.data?.settings;
  if (!s) return null;
  const alpaca = (status.data?.accounts ?? []).filter((a) => a.kind === "alpaca_live").map((a) => a.name);
  const put = (body: Partial<CashMovementSettings>, ok: string) =>
    save.mutate(body, {
      onSuccess: () => toast.success(ok),
      onError: (e) => toast.error(errorMessage(e, "Salvataggio non riuscito")),
    });
  return (
    <div className="flex flex-wrap gap-6 text-sm">
      <label className="flex items-center gap-2">
        <Switch
          checked={s.alerts}
          disabled={save.isPending}
          onCheckedChange={(on) => put({ alerts: on }, on ? "Avvisi Telegram accesi" : "Avvisi Telegram spenti")}
          aria-label="Avvisi Telegram"
        />
        Avvisi Telegram
      </label>
      <label className="flex items-center gap-2">
        <Switch
          checked={s.auto_book}
          disabled={save.isPending}
          onCheckedChange={(on) => (on ? setConfirmAuto(true) : put({ auto_book: false }, "Registrazione automatica spenta"))}
          aria-label="Registrazione automatica (Alpaca)"
        />
        Registrazione automatica (Alpaca)
      </label>
      {confirmAuto && (
        <ConfirmDialog
          open
          onOpenChange={(o) => !o && setConfirmAuto(false)}
          title="Accendere la registrazione automatica?"
          description="Da questa lettura in poi (ogni 5 minuti) i versamenti, prelievi, interessi e dividendi letti da Alpaca entrano da soli nel registro del portafoglio collegato, senza passare da qui. Quelli già letti restano da registrare a mano."
          confirmLabel="Accendi"
          pending={save.isPending}
          onConfirm={() =>
            save.mutate(
              { auto_book: true },
              {
                onSuccess: () => {
                  toast.success("Registrazione automatica accesa");
                  setConfirmAuto(false);
                },
                onError: (e) => toast.error(errorMessage(e, "Salvataggio non riuscito")),
              },
            )
          }
        >
          <p className="text-sm">
            Conti con denaro reale interessati: <strong>{alpaca.length ? alpaca.join(", ") : "nessun conto Alpaca collegato"}</strong>
          </p>
        </ConfirmDialog>
      )}
      <label className="flex items-center gap-2">
        <Switch
          checked={s.ceo}
          disabled={save.isPending}
          onCheckedChange={(on) => put({ ceo: on }, on ? "Avviso al CEO acceso" : "Avviso al CEO spento")}
          aria-label="Avvisa il CEO"
        />
        Avvisa il CEO
      </label>
    </div>
  );
}

function Accounts({ accounts, failed, error }: { accounts: CashMovementAccount[]; failed: boolean; error: unknown }) {
  // revisione 15/12 (2·I3): a failed read is not «no account» (false and reassuring)
  if (failed) {
    return (
      <p className="text-sm text-loss" role="alert">
        Impossibile leggere i conti reali ({errorMessage(error, "errore sconosciuto")}): riprovo tra poco.
      </p>
    );
  }
  if (accounts.length === 0) return <p className="text-sm text-muted">Nessun conto reale collegato.</p>;
  return (
    <ul className="space-y-2 text-sm" aria-label="Ultima lettura dei conti">
      {accounts.map((a) => (
        <li key={a.link_id} className="flex flex-wrap items-baseline gap-x-3">
          <span className="font-medium">{a.name}</span>
          <span className="text-muted">
            Ultima lettura: {a.last_read_at ? `${formatDateTime(a.last_read_at)} · ${a.last_outcome ?? ""}` : "mai"}
          </span>
          {a.last_error && (
            <span className="text-loss" role="status">
              Ultimo errore: {a.last_error}
              {a.error_since && ` (dal ${formatDateTime(a.error_since)})`}
            </span>
          )}
        </li>
      ))}
    </ul>
  );
}

export default function CashMovements() {
  const [filters, setFilters] = useState<CashMovementFilters>(NO_FILTERS);
  const [registering, setRegistering] = useState<CashMovement | null>(null);
  const [ignoring, setIgnoring] = useState<CashMovement | null>(null);
  const admin = useIsAdmin();
  const status = useCashMovementsStatus();
  const query = useCashMovements(filters);
  const accounts = status.data?.accounts ?? [];
  const set = (key: keyof CashMovementFilters) => (e: ChangeEvent<HTMLSelectElement>) =>
    setFilters((f) => ({ ...f, [key]: e.target.value }));

  const columns: Column<CashMovement>[] = [
    { key: "day", header: "Data", cell: (r) => <span className="num">{formatDate(r.day)}</span> },
    { key: "link", header: "Conto", cell: (r) => r.link_name },
    {
      key: "category",
      header: "Tipo",
      cell: (r) => `${CATEGORY_LABEL[r.category] ?? r.category}${r.symbol ? ` ${r.symbol}` : ""}`,
    },
    {
      key: "amount",
      header: "Importo",
      align: "right",
      cell: (r) => <span className="num">{formatSignedMoney(r.amount, r.currency)}</span>,
    },
    { key: "broker_id", header: "Id del broker", cell: (r) => <span className="font-mono text-xs">{r.broker_id}</span> },
    { key: "status", header: "Stato", cell: (r) => <StatusCell row={r} /> },
  ];
  if (admin) {
    columns.push({
      key: "actions",
      header: "",
      cell: (r) =>
        r.status === "da_registrare" || r.status === "solo_avviso" ? (
          <div className="flex gap-2">
            {r.status === "da_registrare" && (
              <Button size="sm" onClick={() => setRegistering(r)}>
                Registra
              </Button>
            )}
            <Button size="sm" variant="outline" onClick={() => setIgnoring(r)}>
              Ignora
            </Button>
          </div>
        ) : null,
    });
  }

  return (
    <div className="space-y-4">
      <PageHeader title="Movimenti dei conti reali" />
      <p className="flex items-center gap-2 text-sm text-muted">
        <Banknote className="h-4 w-4" aria-hidden />
        Versamenti, prelievi, interessi e dividendi letti dai conti reali ogni 5 minuti, e cosa ne è stato nel nostro
        registro. Per eToro i movimenti sono dedotti dalla cassa: si registrano da qui.
      </p>
      <Card>
        <CardHeader>
          <CardTitle>Conti</CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <Accounts accounts={accounts} failed={status.isError} error={status.error} />
          <AdminOnly>
            <Settings />
          </AdminOnly>
        </CardContent>
      </Card>
      <Card>
        <CardContent className="space-y-4 pt-6">
          <div className="flex flex-wrap items-end gap-3">
            <div className="space-y-1">
              <Label htmlFor="moves-link">Conto</Label>
              <select id="moves-link" className={`${selectClass} w-48`} value={filters.link_id} onChange={set("link_id")}>
                <option value="">Tutti</option>
                {accounts.map((a) => (
                  <option key={a.link_id} value={a.link_id}>
                    {a.name}
                  </option>
                ))}
              </select>
            </div>
            <div className="space-y-1">
              <Label htmlFor="moves-category">Tipo</Label>
              <select id="moves-category" className={`${selectClass} w-48`} value={filters.category} onChange={set("category")}>
                <option value="">Tutti</option>
                {Object.entries(CATEGORY_LABEL).map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </select>
            </div>
          </div>
          {query.isError && <p className="text-sm text-loss">{errorMessage(query.error, "Impossibile caricare i movimenti")}</p>}
          <DataTable
            aria-label="Movimenti dei conti reali"
            columns={columns}
            rows={query.data}
            rowKey={(r) => String(r.id)}
            loading={query.isLoading}
            empty="Nessun movimento"
          />
        </CardContent>
      </Card>
      {registering && (
        <RegisterDialog
          row={registering}
          account={accounts.find((a) => a.link_id === registering.link_id)}
          onClose={() => setRegistering(null)}
        />
      )}
      {ignoring && <IgnoreDialog row={ignoring} onClose={() => setIgnoring(null)} />}
    </div>
  );
}
