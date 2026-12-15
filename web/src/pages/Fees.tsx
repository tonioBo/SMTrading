import { Pencil, Plus, PowerOff } from "lucide-react";
import { useState, type FormEvent } from "react";
import { useDeactivateFeeRule, useFeeRules, useSaveFeeRule, useSimulateFeeRule } from "@/api/hooks/fees";
import { usePortfolioNames, usePortfolios } from "@/api/hooks/portfolios";
import type { AssetClass, FeeRule, FeeRuleInput, FeeScope, FeeSide, FeeTier } from "@/api/types";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { DataTable, type Column } from "@/components/DataTable";
import { AmountPreview } from "@/components/AmountPreview";
import { FormField, selectClass } from "@/components/FormField";
import { PageHeader } from "@/components/PageHeader";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { normalizeAmount, subtractDecimal, toInputDecimal } from "@/lib/decimal";
import { errorDetail, errorField, errorMessage } from "@/lib/errors";
import { buildTiers, type TierRow } from "@/lib/feeTiers";
import { assetClassLabel } from "@/lib/labels";
import { formatDecimal, formatMoney, formatQty } from "@/lib/format";
import { AdminOnly } from "@/components/AdminOnly";

const ASSET_CLASSES: AssetClass[] = ["us_equity", "eu_equity", "crypto", "forex"];
const SCOPE_LABEL: Record<FeeScope, string> = { global: "globale", asset_class: "classe di asset", portfolio: "portafoglio" };
const SIDE_LABEL: Record<FeeSide, string> = { both: "entrambi", buy: "acquisto", sell: "vendita" };

function tiersText(tiers: FeeTier[] | null): string {
  if (!tiers?.length) return "—";
  return tiers
    .map((t) => (t.up_to === null ? `oltre: ${formatQty(t.pct)}%` : `fino a ${formatDecimal(t.up_to, 0)}: ${formatQty(t.pct)}%`))
    .join("; ");
}


interface FormState {
  name: string;
  scope: FeeScope;
  scope_ref: string;
  asset_class: AssetClass | "";
  side: FeeSide;
  currency: string;
  fixed: string;
  pct: string;
  min_fee: string;
  max_fee: string;
  fx_pct: string;
  per_lot: string;
  priority: string;
  active: boolean;
  tiers: TierRow[];
}

function initialForm(rule: FeeRule | null): FormState {
  if (!rule) {
    return {
      name: "", scope: "global", scope_ref: "", asset_class: "", side: "both", currency: "EUR", fixed: "0", pct: "0",
      min_fee: "", max_fee: "", fx_pct: "0", per_lot: "0", priority: "0", active: true, tiers: [],
    };
  }
  return {
    name: rule.name,
    scope: rule.scope,
    scope_ref: rule.scope_ref ?? "",
    asset_class: rule.asset_class ?? "",
    side: rule.side,
    currency: rule.currency,
    fixed: toInputDecimal(rule.fixed),
    pct: toInputDecimal(rule.pct),
    min_fee: toInputDecimal(rule.min_fee),
    max_fee: toInputDecimal(rule.max_fee),
    fx_pct: toInputDecimal(rule.fx_pct),
    per_lot: toInputDecimal(rule.per_lot ?? "0"),
    priority: String(rule.priority),
    active: rule.active,
    tiers: (rule.tiers ?? []).map((t) => ({ up_to: toInputDecimal(t.up_to), pct: toInputDecimal(t.pct) })),
  };
}

const FORM_FIELDS = ["name", "scope", "scope_ref", "asset_class", "side", "currency", "fixed", "pct", "min_fee", "max_fee", "fx_pct", "per_lot", "priority", "tiers", "active"];

/** Mounted per opening: the form is initialised from `rule` (null = new rule). */
function RuleDialog({ rule, onClose }: { rule: FeeRule | null; onClose: () => void }) {
  const [form, setForm] = useState(() => initialForm(rule));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [tierErrors, setTierErrors] = useState<Record<number, string>>({});
  const portfolios = usePortfolios({ all: true });
  const save = useSaveFeeRule();

  const set = <K extends keyof FormState>(field: K, value: FormState[K]) => setForm((f) => ({ ...f, [field]: value }));
  const text = (field: keyof FormState) => (e: { target: { value: string } }) => set(field, e.target.value as never);
  const setTier = (i: number, patch: Partial<TierRow>) =>
    set("tiers", form.tiers.map((t, j) => (j === i ? { ...t, ...patch } : t)));

  const serverField = errorField(save.error);
  const fieldError = (field: string) =>
    errors[field] ?? (save.error && serverField === field ? errorMessage(save.error) : null);
  const generalError = save.error && (!serverField || !FORM_FIELDS.includes(serverField)) ? errorMessage(save.error) : null;

  function submit(e: FormEvent) {
    e.preventDefault();
    const errs: Record<string, string> = {};
    if (!form.name.trim()) errs.name = "Il nome è obbligatorio";
    if (form.scope !== "global" && !form.scope_ref) errs.scope_ref = "Il riferimento è obbligatorio";
    if (!/^[A-Za-z0-9]{2,16}$/.test(form.currency.trim())) errs.currency = "Valuta non valida";
    const fixed = normalizeAmount(form.fixed || "0");
    const pct = normalizeAmount(form.pct || "0");
    const fx = normalizeAmount(form.fx_pct || "0");
    const perLot = normalizeAmount(form.per_lot || "0");
    const min = form.min_fee.trim() ? normalizeAmount(form.min_fee) : null;
    const max = form.max_fee.trim() ? normalizeAmount(form.max_fee) : null;
    if (fixed === null) errs.fixed = "Importo non valido";
    if (pct === null) errs.pct = "Percentuale non valida";
    if (fx === null) errs.fx_pct = "Percentuale non valida";
    if (perLot === null) errs.per_lot = "Importo non valido";
    if (form.min_fee.trim() && min === null) errs.min_fee = "Importo non valido";
    if (form.max_fee.trim() && max === null) errs.max_fee = "Importo non valido";
    const gap = min !== null && max !== null ? subtractDecimal(min, max) : null;
    if (gap !== null && !gap.startsWith("-") && gap !== "0") errs.min_fee = "Il minimo non può superare il massimo";
    if (!/^-?\d+$/.test(form.priority.trim())) errs.priority = "Inserisci un intero";
    const { tiers, rowErrors } = buildTiers(form.tiers);
    setTierErrors(rowErrors);
    setErrors(errs);
    if (Object.keys(errs).length || Object.keys(rowErrors).length) return;

    const input: FeeRuleInput = {
      name: form.name.trim(),
      scope: form.scope,
      scope_ref: form.scope === "global" ? null : form.scope_ref,
      asset_class: form.scope === "portfolio" && form.asset_class ? form.asset_class : null,
      side: form.side,
      currency: form.currency.trim().toUpperCase(),
      fixed: fixed!,
      pct: pct!,
      min_fee: min,
      max_fee: max,
      tiers,
      fx_pct: fx!,
      per_lot: perLot!,
      priority: Number(form.priority.trim()),
      active: form.active,
    };
    save.mutate({ id: rule?.id ?? null, rule: input }, { onSuccess: onClose });
  }

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>Regola di commissione</DialogTitle>
          <DialogDescription>Gli scaglioni sono in ordine crescente; l'ultimo vale "oltre".</DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="grid gap-3 sm:grid-cols-2" noValidate>
          <div className="sm:col-span-2">
            <FormField label="Nome" error={fieldError("name")}>
              <Input value={form.name} onChange={text("name")} autoFocus />
            </FormField>
          </div>
          <FormField label="Portata" error={fieldError("scope")}>
            <select
              className={selectClass}
              value={form.scope}
              onChange={(e) => setForm((f) => ({ ...f, scope: e.target.value as FeeScope, scope_ref: "", asset_class: "" }))}
            >
              {(Object.keys(SCOPE_LABEL) as FeeScope[]).map((s) => (
                <option key={s} value={s}>
                  {SCOPE_LABEL[s]}
                </option>
              ))}
            </select>
          </FormField>
          {form.scope === "global" ? (
            <div />
          ) : (
            <FormField label="Riferimento" error={fieldError("scope_ref")}>
              <select className={selectClass} value={form.scope_ref} onChange={text("scope_ref")}>
                <option value="">Seleziona…</option>
                {form.scope === "asset_class"
                  ? ASSET_CLASSES.map((c) => (
                      <option key={c} value={c}>
                        {assetClassLabel(c)}
                      </option>
                    ))
                  : portfolios.data?.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name}
                      </option>
                    ))}
              </select>
            </FormField>
          )}
          {form.scope === "portfolio" && (
            <FormField label="Classe" error={fieldError("asset_class")} hint="vuoto = tutte le classi">
              <select className={selectClass} value={form.asset_class} onChange={text("asset_class")}>
                <option value="">Tutte</option>
                {ASSET_CLASSES.map((c) => (
                  <option key={c} value={c}>
                    {assetClassLabel(c)}
                  </option>
                ))}
              </select>
            </FormField>
          )}
          <FormField label="Lato" error={fieldError("side")}>
            <select className={selectClass} value={form.side} onChange={text("side")}>
              {(Object.keys(SIDE_LABEL) as FeeSide[]).map((s) => (
                <option key={s} value={s}>
                  {SIDE_LABEL[s]}
                </option>
              ))}
            </select>
          </FormField>
          <FormField label="Valuta" error={fieldError("currency")}>
            <Input value={form.currency} onChange={text("currency")} />
          </FormField>
          <FormField label="Commissione fissa" error={fieldError("fixed")}>
            <Input value={form.fixed} onChange={text("fixed")} inputMode="decimal" />
          </FormField>
          <FormField label="Commissione %" error={fieldError("pct")}>
            <Input value={form.pct} onChange={text("pct")} inputMode="decimal" />
          </FormField>
          <FormField label="Minimo" error={fieldError("min_fee")}>
            <Input value={form.min_fee} onChange={text("min_fee")} inputMode="decimal" />
          </FormField>
          <FormField label="Massimo" error={fieldError("max_fee")}>
            <Input value={form.max_fee} onChange={text("max_fee")} inputMode="decimal" />
          </FormField>
          <FormField label="Cambio %" error={fieldError("fx_pct")}>
            <Input value={form.fx_pct} onChange={text("fx_pct")} inputMode="decimal" />
          </FormField>
          <FormField label="Per contratto (opzioni)" error={fieldError("per_lot")}>
            <Input value={form.per_lot} onChange={text("per_lot")} inputMode="decimal" />
          </FormField>
          <FormField label="Priorità" error={fieldError("priority")}>
            <Input value={form.priority} onChange={text("priority")} inputMode="numeric" />
          </FormField>

          <fieldset className="space-y-2 sm:col-span-2">
            <legend className="mb-1 text-sm font-medium">Scaglioni (% per controvalore)</legend>
            {form.tiers.map((t, i) => {
              const last = i === form.tiers.length - 1;
              return (
                <div key={i} className="flex items-start gap-2">
                  <div className="flex-1">
                    <Input
                      aria-label={`Limite scaglione ${i + 1}`}
                      value={last ? "oltre" : t.up_to}
                      disabled={last}
                      inputMode="decimal"
                      placeholder="fino a"
                      onChange={(e) => setTier(i, { up_to: e.target.value })}
                    />
                    {!last && (
                      <p className="mt-1 text-xs text-muted">
                        <AmountPreview input={t.up_to} currency={form.currency} />
                      </p>
                    )}
                  </div>
                  <div className="flex-1">
                    <Input
                      aria-label={`Percentuale scaglione ${i + 1}`}
                      value={t.pct}
                      inputMode="decimal"
                      placeholder="%"
                      onChange={(e) => setTier(i, { pct: e.target.value })}
                    />
                    <p className="mt-1 text-xs text-muted">
                      <AmountPreview input={t.pct} suffix="%" />
                    </p>
                    {tierErrors[i] && <p className="mt-1 text-xs text-loss">{tierErrors[i]}</p>}
                  </div>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    aria-label={`Rimuovi scaglione ${i + 1}`}
                    onClick={() => set("tiers", form.tiers.filter((_, j) => j !== i))}
                  >
                    Rimuovi
                  </Button>
                </div>
              );
            })}
            {fieldError("tiers") && <p className="text-xs text-loss">{fieldError("tiers")}</p>}
            <Button type="button" variant="outline" size="sm" onClick={() => set("tiers", [...form.tiers, { up_to: "", pct: "" }])}>
              <Plus />
              Aggiungi scaglione
            </Button>
          </fieldset>

          <div className="flex items-center gap-2 sm:col-span-2">
            <input
              id="fee-active"
              type="checkbox"
              checked={form.active}
              onChange={(e) => set("active", e.target.checked)}
              className="h-4 w-4 accent-[rgb(var(--accent))]"
            />
            <label htmlFor="fee-active">Attiva</label>
            {fieldError("active") && <span className="text-xs text-loss">{fieldError("active")}</span>}
          </div>
          {generalError && (
            <p role="alert" className="text-sm text-loss sm:col-span-2">
              {generalError}
            </p>
          )}
          <DialogFooter className="sm:col-span-2">
            <Button type="button" variant="outline" onClick={onClose} disabled={save.isPending}>
              Annulla
            </Button>
            <Button type="submit" disabled={save.isPending}>
              Salva
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

const CURRENCIES = ["EUR", "USD", "GBP", "CHF", "JPY"];

/** «Simula commissione»: the rule that wins and its amounts for a hypothetical trade. */
function Simulator() {
  const portfolios = usePortfolios({ all: true }); // every active one (configuration)
  const simulate = useSimulateFeeRule();
  const [portfolioId, setPortfolioId] = useState("");
  const [assetClass, setAssetClass] = useState<AssetClass>("us_equity");
  const [side, setSide] = useState<"buy" | "sell">("buy");
  const [amount, setAmount] = useState("");
  const [currency, setCurrency] = useState("USD");
  const [error, setError] = useState<string | null>(null);

  function submit(e: FormEvent) {
    e.preventDefault();
    const value = normalizeAmount(amount);
    if (!portfolioId) return setError("Scegli un portafoglio");
    if (value === null) return setError("Importo non valido");
    setError(null);
    simulate.mutate({ portfolio_id: portfolioId, asset_class: assetClass, side, notional: value, currency });
  }

  const res = simulate.data;
  return (
    <Card className="mt-6">
      <CardHeader>
        <CardTitle>Simula commissione</CardTitle>
      </CardHeader>
      <CardContent>
        <form aria-label="Simula commissione" onSubmit={submit} className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5" noValidate>
          <FormField label="Portafoglio">
            <select className={selectClass} value={portfolioId} onChange={(e) => setPortfolioId(e.target.value)}>
              <option value="">Seleziona…</option>
              {portfolios.data?.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          </FormField>
          <FormField label="Classe di asset">
            <select className={selectClass} value={assetClass} onChange={(e) => setAssetClass(e.target.value as AssetClass)}>
              {ASSET_CLASSES.map((c) => (
                <option key={c} value={c}>
                  {assetClassLabel(c)}
                </option>
              ))}
            </select>
          </FormField>
          <FormField label="Lato">
            <select className={selectClass} value={side} onChange={(e) => setSide(e.target.value as "buy" | "sell")}>
              <option value="buy">acquisto</option>
              <option value="sell">vendita</option>
            </select>
          </FormField>
          <FormField label="Controvalore">
            <Input value={amount} onChange={(e) => setAmount(e.target.value)} inputMode="decimal" placeholder="1.000,00" />
          </FormField>
          <FormField label="Valuta dello strumento">
            <select className={selectClass} value={currency} onChange={(e) => setCurrency(e.target.value)}>
              {CURRENCIES.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
          </FormField>
          <div className="sm:col-span-2 lg:col-span-5">
            <Button type="submit" disabled={simulate.isPending}>
              Simula
            </Button>
          </div>
        </form>
        {(error || simulate.error) && (
          <p role="alert" className="mt-3 text-sm text-loss">
            {error ?? errorMessage(simulate.error)}
          </p>
        )}
        {res && (
          <section aria-label="Risultato simulazione" className="mt-4 grid gap-1 text-sm">
            <div>
              Regola applicata: <strong>{res.rule_name}</strong> <span className="text-muted">({SCOPE_LABEL[res.scope]})</span>
            </div>
            <div>
              Commissione: <span className="num">{formatMoney(res.fee, res.currency)}</span>
            </div>
            <div>
              Commissione di cambio: <span className="num">{formatMoney(res.fx_fee, res.fx_currency)}</span>
            </div>
          </section>
        )}
      </CardContent>
    </Card>
  );
}

const isZero = (v: string) => /^-?0*(\.0*)?$/.test(v);

/** One readable string: "0 €" / "1,00 € + 0,1% (min 0,50 €, max 20,00 €)" / tiers chip. */
function FeeSummary({ rule: r }: { rule: FeeRule }) {
  const [open, setOpen] = useState(false);
  const parts: React.ReactNode[] = [];
  if (!isZero(r.fixed)) parts.push(formatMoney(r.fixed, r.currency));
  if (r.per_lot && !isZero(r.per_lot)) parts.push(`${formatQty(r.per_lot)} ${r.currency} per contratto`);
  if (r.tiers?.length) {
    parts.push(
      <button key="tiers" type="button" aria-expanded={open} onClick={() => setOpen((v) => !v)}
        className="rounded-md border border-accent/40 bg-accent/10 px-1.5 py-0.5 text-xs hover:bg-accent/20">
        scaglioni
      </button>,
    );
  } else if (!isZero(r.pct)) {
    parts.push(`${formatQty(r.pct)}%`);
  }
  const bounds = [r.min_fee !== null && `min ${formatMoney(r.min_fee, r.currency)}`, r.max_fee !== null && `max ${formatMoney(r.max_fee, r.currency)}`].filter(Boolean);
  return (
    <div>
      <span className="num inline-flex flex-wrap items-center gap-1">
        {parts.length === 0 ? formatMoney("0", r.currency) : parts.flatMap((p, i) => (i ? [" + ", p] : [p]))}
        {bounds.length > 0 && <span className="text-muted">({bounds.join(", ")})</span>}
      </span>
      {open && r.tiers && <p className="mt-1 text-xs text-muted">{tiersText(r.tiers)}</p>}
    </div>
  );
}

export default function Fees() {
  const { data, isLoading, isError } = useFeeRules();
  const portfolios = usePortfolioNames(); // names of every rule's portfolio, none valued
  const deactivate = useDeactivateFeeRule();
  const [editing, setEditing] = useState<FeeRule | "new" | null>(null);
  const [showInactive, setShowInactive] = useState(false);
  // revisione 15/12 (2·I4): 24 of the 31 active rules were of portfolios archived on 08/12
  const [showArchived, setShowArchived] = useState(false);
  const [confirming, setConfirming] = useState<FeeRule | null>(null);
  const portfolioOf = (r: FeeRule) => (r.scope === "portfolio" ? portfolios.data?.find((x) => x.id === r.scope_ref) : undefined);
  const askDeactivate = (r: FeeRule) => {
    deactivate.reset();
    if (portfolioOf(r)?.real) setConfirming(r);
    else deactivate.mutate(r.id);
  };
  const appliesTo = (r: FeeRule): string => {
    if (r.scope === "global") return "Tutti";
    if (r.scope === "asset_class") return `Classe: ${assetClassLabel(r.scope_ref ?? "")}`;
    const p = portfolioOf(r);
    if (!p) return `Portafoglio: ${r.scope_ref ?? "—"}`;
    return `Portafoglio: ${p.name}${p.status === "archived" ? " (archiviato)" : ""}`;
  };
  const archivedRule = (r: FeeRule) => portfolioOf(r)?.status === "archived";
  const hiddenArchived = data?.filter((r) => (showInactive || r.active) && archivedRule(r)).length ?? 0;
  const rows = data?.filter((r) => (showInactive || r.active) && (showArchived || !archivedRule(r)));
  const ruleClass = (r: FeeRule): string => {
    if (r.scope === "asset_class") return assetClassLabel(r.scope_ref ?? "");
    return r.asset_class ? assetClassLabel(r.asset_class) : "tutte";
  };

  const columns: Column<FeeRule>[] = [
    { key: "name", header: "Nome", sortValue: (r) => r.name, cell: (r) => r.name },
    { key: "applies", header: "Si applica a", sortValue: (r) => appliesTo(r), cell: (r) => appliesTo(r) },
    { key: "class", header: "Classe", sortValue: (r) => ruleClass(r), cell: (r) => ruleClass(r) },
    { key: "side", header: "Lato", cell: (r) => SIDE_LABEL[r.side] },
    { key: "fee", header: "Commissione", cell: (r) => <FeeSummary rule={r} /> },
    { key: "fx", header: "Cambio %", align: "right", cell: (r) => <span className="num">{formatQty(r.fx_pct)}%</span> },
    {
      key: "priority",
      header: "Priorità",
      align: "right",
      sortValue: (r) => r.priority,
      cell: (r) => <span className="num">{r.priority}</span>,
    },
    { key: "active", header: "Attiva", cell: (r) => (r.active ? "Sì" : "No") },
    {
      key: "actions",
      header: "Azioni",
      align: "right",
      cell: (r) => (
        <AdminOnly>
          <div className="flex justify-end gap-1">
            <Button size="sm" variant="outline" aria-label={`Modifica ${r.name}`} onClick={() => setEditing(r)}>
              <Pencil />
              Modifica
            </Button>
            {r.active && (
              <Button
                size="sm"
                variant="outline"
                aria-label={`Disattiva ${r.name}`}
                disabled={deactivate.isPending}
                onClick={() => askDeactivate(r)}
              >
                <PowerOff />
                Disattiva
              </Button>
            )}
          </div>
        </AdminOnly>
      ),
    },
  ];

  return (
    <div>
      <PageHeader title="Commissioni">
        <AdminOnly>
          <Button onClick={() => setEditing("new")}>
            <Plus />
            Nuova regola
          </Button>
        </AdminOnly>
      </PageHeader>
      {isError && <p className="mb-4 text-loss">Impossibile caricare le regole</p>}
      {deactivate.error && !confirming && (
        <p role="alert" className="mb-4 text-loss">
          {errorMessage(deactivate.error)}
        </p>
      )}
      <Card>
        <CardContent className="overflow-x-auto pt-6">
          <label className="mb-3 flex items-center gap-2 text-sm">
            <input type="checkbox" checked={showInactive} onChange={(e) => setShowInactive(e.target.checked)} className="h-4 w-4 accent-[rgb(var(--accent))]" />
            Mostra disattivate
          </label>
          <label className="mb-3 flex items-center gap-2 text-sm">
            <input type="checkbox" checked={showArchived} onChange={(e) => setShowArchived(e.target.checked)} className="h-4 w-4 accent-[rgb(var(--accent))]" />
            Mostra le regole dei portafogli archiviati
          </label>
          {!showArchived && hiddenArchived > 0 && (
            <p className="-mt-2 mb-3 text-xs text-muted">{hiddenArchived} regole di portafogli archiviati nascoste.</p>
          )}
          <DataTable
            aria-label="Regole di commissione"
            columns={columns}
            rows={rows}
            rowKey={(r) => r.id}
            loading={isLoading}
            empty="Nessuna regola"
          />
        </CardContent>
      </Card>
      <AdminOnly>
        <Simulator />
      </AdminOnly>
      {editing && <RuleDialog rule={editing === "new" ? null : editing} onClose={() => setEditing(null)} />}
      {confirming && (
        <ConfirmDialog
          open
          onOpenChange={(o) => !o && setConfirming(null)}
          title={`Disattivare «${confirming.name}»?`}
          description={`È una regola di un conto con denaro reale (${portfolioOf(confirming)?.name ?? ""}): le stime dei costi degli ordini, i controlli delle regole automatiche e le prove sullo storico useranno la regola successiva (di classe o globale).`}
          confirmLabel="Disattiva"
          destructive
          pending={deactivate.isPending}
          error={deactivate.error ? errorMessage(deactivate.error) : null}
          errorDetail={errorDetail(deactivate.error)}
          onConfirm={() => deactivate.mutate(confirming.id, { onSuccess: () => setConfirming(null) })}
        />
      )}
    </div>
  );
}
