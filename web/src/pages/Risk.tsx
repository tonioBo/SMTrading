import { Plus } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { useAppSettings, useInterestRates, useSaveAppSettings, useSaveInterestRates, useSaveRiskProfile } from "@/api/hooks/risk";
import { usePortfolios, useRiskProfiles } from "@/api/hooks/portfolios";
import type { AppSettings, AssetClass, InterestKind, InterestRate, RiskProfile, RiskProfileInput, RiskProfileOptions } from "@/api/types";
import { FormField, selectClass } from "@/components/FormField";
import { HaltSection } from "@/components/HaltSection";
import { KillSwitchButton } from "@/components/KillSwitchButton";
import { NameWarning } from "@/components/NameWarning";
import { RiskProfileCard } from "@/components/RiskProfileCard";
import { PageHeader } from "@/components/PageHeader";
import { TagInput } from "@/components/TagInput";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { normalizeAmount, toInputDecimal } from "@/lib/decimal";
import { errorField, errorMessage } from "@/lib/errors";
import { AdminFieldset, AdminOnly } from "@/components/AdminOnly";

const DESCRIPTION_MAX = 500;
const ASSET_CLASSES: AssetClass[] = ["us_equity", "eu_equity", "crypto", "forex"];

// --- risk profiles ---------------------------------------------------------------

type LimitField = "max_order_notional_eur" | "max_position_pct" | "max_daily_loss_pct" | "max_daily_loss_eur";
const LIMITS: { field: LimitField; label: string }[] = [
  { field: "max_order_notional_eur", label: "Controvalore massimo per ordine (EUR)" },
  { field: "max_position_pct", label: "Posizione massima (% equity)" },
  { field: "max_daily_loss_pct", label: "Perdita giornaliera massima (%)" },
  { field: "max_daily_loss_eur", label: "Perdita giornaliera massima (EUR)" },
];
const PROFILE_FIELDS = [
  "name",
  "description",
  "short_allowed",
  "allowed_symbols",
  "allowed_asset_classes",
  "allowed_markets",
  "day_close_limit_margin_pct",
  ...LIMITS.map((l) => l.field),
];
/** Safety close at the end of the session: limit margin in percent, 0 < x <= 5 (default 0.5). */
const DAY_MARGIN_MAX = 5;
const DAY_MARGIN_DEFAULT = "0.5";
const DAY_MARGIN_ERROR = `Inserisci un valore maggiore di 0 e al massimo ${DAY_MARGIN_MAX}`;

// --- options limits (spec opzioni §8), shown only with the options system switch on ----

type OptionField = Exclude<keyof RiskProfileOptions, "options_enabled">;
const OPTION_LIMITS: { field: OptionField; label: string; int: boolean; fallback: string }[] = [
  { field: "options_max_premium_trade_eur", label: "Premio massimo per ordine (EUR)", int: false, fallback: "200" },
  { field: "options_max_pct", label: "Opzioni in portafoglio al massimo (% del patrimonio)", int: false, fallback: "5" },
  { field: "options_max_contracts_order", label: "Contratti massimi per ordine", int: true, fallback: "5" },
  { field: "options_min_dte", label: "Giorni minimi alla scadenza", int: true, fallback: "7" },
  { field: "options_max_dte", label: "Giorni massimi alla scadenza", int: true, fallback: "120" },
  { field: "options_max_spread_pct", label: "Spread massimo denaro-lettera (%)", int: false, fallback: "15" },
  { field: "options_close_days_before", label: "Chiusura automatica: giorni di borsa prima della scadenza", int: true, fallback: "1" },
];
const OPTION_FIELDS = ["options_enabled", ...OPTION_LIMITS.map((o) => o.field)];

function OptionsFields({
  enabled,
  setEnabled,
  values,
  setValues,
  fieldError,
}: {
  enabled: boolean;
  setEnabled: (v: boolean) => void;
  values: Record<OptionField, string>;
  setValues: (f: (v: Record<OptionField, string>) => Record<OptionField, string>) => void;
  fieldError: (field: string) => string | null | undefined;
}) {
  return (
    <fieldset className="grid gap-3 rounded-md border border-border p-3 sm:col-span-2 sm:grid-cols-2">
      <legend className="px-1 text-sm font-medium">Opzioni</legend>
      <div className="flex items-center gap-2 sm:col-span-2">
        <input id="risk-options" type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} className="h-4 w-4 accent-[rgb(var(--accent))]" />
        <label htmlFor="risk-options">Opzioni ammesse</label>
      </div>
      {OPTION_LIMITS.map(({ field, label, int }) => (
        <FormField key={field} label={label} error={fieldError(field)}>
          <Input value={values[field]} inputMode={int ? "numeric" : "decimal"} onChange={(e) => setValues((v) => ({ ...v, [field]: e.target.value }))} />
        </FormField>
      ))}
      <p className="text-xs text-muted sm:col-span-2">Solo acquisti per aprire e vendite per chiudere, pagati con la liquidità; il portafoglio deve ammettere le opzioni.</p>
    </fieldset>
  );
}

/** One field of a profile before and after the edit (`removed`: a limit that had a value
 * and is now empty, i.e. no limit any more). */
interface ProfileChange {
  label: string;
  before: string;
  after: string;
  removed: boolean;
}

const NO_LIMIT = "nessun limite";
const listText = (v: string[]) => (v.length ? v.join(", ") : "tutti");
const limitText = (v: string | null | undefined) => (v == null || v === "" ? NO_LIMIT : toInputDecimal(v));

/** The fields an edit changes, in the form's order (owner revisione 15/12, 2·G1). */
function profileChanges(before: RiskProfile, after: RiskProfileInput): ProfileChange[] {
  const out: ProfileChange[] = [];
  const push = (label: string, b: string, a: string, removed = false) => {
    if (b !== a) out.push({ label, before: b, after: a, removed });
  };
  push("Nome", before.name, after.name);
  push("Quando usarlo", before.description ?? "—", after.description ?? "—");
  for (const { field, label } of LIMITS) {
    const b = before[field];
    const a = after[field];
    if (b != null && a != null && Number(b) === Number(a)) continue;
    push(label, limitText(b), limitText(a), b != null && b !== "" && (a == null || a === ""));
  }
  push("Simboli ammessi", listText(before.allowed_symbols), listText(after.allowed_symbols ?? []));
  push("Classi di asset ammesse", listText(before.allowed_asset_classes), listText(after.allowed_asset_classes ?? []));
  push("Mercati ammessi", listText(before.allowed_markets), listText(after.allowed_markets ?? []));
  push("Vendite allo scoperto", before.short_allowed ? "consentite" : "vietate", after.short_allowed ? "consentite" : "vietate");
  const bm = before.day_close_limit_margin_pct ?? DAY_MARGIN_DEFAULT;
  const am = after.day_close_limit_margin_pct ?? DAY_MARGIN_DEFAULT;
  if (Number(bm) !== Number(am)) push("Margine del limite nella chiusura di sicurezza (%)", toInputDecimal(bm), toInputDecimal(am));
  if (after.options_enabled !== undefined && Boolean(before.options_enabled) !== after.options_enabled) {
    push("Opzioni ammesse", before.options_enabled ? "sì" : "no", after.options_enabled ? "sì" : "no");
  }
  for (const { field, label } of OPTION_LIMITS) {
    const a = after[field];
    const b = before[field];
    if (a === undefined || (b != null && Number(b) === Number(a))) continue;
    push(label, b == null ? "—" : toInputDecimal(String(b)), toInputDecimal(String(a)));
  }
  return out;
}

function ProfileReview({ changes, realNames }: { changes: ProfileChange[]; realNames: string[] }) {
  const removed = changes.some((c) => c.removed);
  return (
    <section aria-label="Riepilogo delle modifiche" className="space-y-3 text-sm">
      {realNames.length > 0 && (
        <p className="rounded-md border border-loss/40 bg-loss/10 px-3 py-2 text-loss">
          🔴 Questo profilo vale per conti con denaro reale: <strong>{realNames.join(", ")}</strong>. Le modifiche valgono dal prossimo ordine.
        </p>
      )}
      {removed && <p className="font-medium text-loss">Un campo svuotato toglie il limite: su quel punto il conto non avrà più alcun controllo.</p>}
      <ul className="space-y-1">
        {changes.map((c) => (
          <li key={c.label} className="flex flex-wrap items-baseline gap-x-2 border-b border-border py-1">
            <span className="text-muted">{c.label}:</span>
            <span className="num">{c.before}</span>
            <span aria-hidden>→</span>
            <span className={c.removed ? "num font-semibold text-loss" : "num font-semibold"}>{c.after}</span>
            {c.removed && <span className="text-xs font-bold text-loss">LIMITE TOLTO</span>}
          </li>
        ))}
      </ul>
    </section>
  );
}

function ProfileDialog({ profile, onClose }: { profile: RiskProfile | null; onClose: () => void }) {
  const portfolios = usePortfolios();
  // the real-money portfolios using this profile (the general list holds the real ones)
  const realNames = profile
    ? (portfolios.data ?? []).filter((p) => p.risk_profile_id === profile.id && (p.live_state || p.mode === "reale")).map((p) => p.name)
    : [];
  const [review, setReview] = useState<{ input: RiskProfileInput; changes: ProfileChange[] } | null>(null);
  const optionsOn = useAppSettings().data?.options?.on === true;
  const [optionsEnabled, setOptionsEnabled] = useState(profile?.options_enabled ?? false);
  const [optionValues, setOptionValues] = useState<Record<OptionField, string>>(
    () => Object.fromEntries(OPTION_LIMITS.map(({ field, int, fallback }) => {
      const v = profile?.[field];
      return [field, v === undefined || v === null ? (int ? fallback : toInputDecimal(fallback)) : int ? String(v) : toInputDecimal(String(v))];
    })) as Record<OptionField, string>,
  );
  const [name, setName] = useState(profile?.name ?? "");
  const [limits, setLimits] = useState<Record<LimitField, string>>(() => ({
    max_order_notional_eur: toInputDecimal(profile?.max_order_notional_eur),
    max_position_pct: toInputDecimal(profile?.max_position_pct),
    max_daily_loss_pct: toInputDecimal(profile?.max_daily_loss_pct),
    max_daily_loss_eur: toInputDecimal(profile?.max_daily_loss_eur),
  }));
  const [symbols, setSymbols] = useState(profile?.allowed_symbols ?? []);
  const [classes, setClasses] = useState(profile?.allowed_asset_classes ?? []);
  const [markets, setMarkets] = useState(profile?.allowed_markets ?? []);
  const [short, setShort] = useState(profile?.short_allowed ?? true);
  const [description, setDescription] = useState(profile?.description ?? "");
  const [dayMargin, setDayMargin] = useState(toInputDecimal(profile?.day_close_limit_margin_pct ?? DAY_MARGIN_DEFAULT));
  const [errors, setErrors] = useState<Record<string, string>>({});
  // saved with a name warning: the dialog stays open on it until it is closed
  const [nameWarning, setNameWarning] = useState<string | null>(null);
  const save = useSaveRiskProfile();

  const serverField = errorField(save.error);
  const fieldError = (field: string) => errors[field] ?? (save.error && serverField === field ? errorMessage(save.error) : null);
  const generalError = save.error && (!serverField || ![...PROFILE_FIELDS, ...(optionsOn ? OPTION_FIELDS : [])].includes(serverField)) ? errorMessage(save.error) : null;

  function submit(e: FormEvent) {
    e.preventDefault();
    const errs: Record<string, string> = {};
    if (!name.trim()) errs.name = "Il nome è obbligatorio";
    if (description.trim().length > DESCRIPTION_MAX) errs.description = `Massimo ${DESCRIPTION_MAX} caratteri`;
    const parsed = {} as Record<LimitField, string | null>;
    for (const { field } of LIMITS) {
      const raw = limits[field].trim();
      parsed[field] = raw ? normalizeAmount(raw) : null;
      if (raw && parsed[field] === null) errs[field] = "Importo non valido";
    }
    const margin = normalizeAmount(dayMargin);
    if (margin === null || !(Number(margin) > 0 && Number(margin) <= DAY_MARGIN_MAX)) errs.day_close_limit_margin_pct = DAY_MARGIN_ERROR;
    const options: RiskProfileOptions = {};
    if (optionsOn) {
      const out: Record<string, string | number | boolean> = { options_enabled: optionsEnabled };
      for (const { field, int } of OPTION_LIMITS) {
        const raw = optionValues[field].trim();
        if (int) {
          if (!/^\d+$/.test(raw)) errs[field] = "Inserisci un numero intero";
          else out[field] = Number(raw);
        } else {
          const n = normalizeAmount(raw);
          if (n === null || !(Number(n) > 0)) errs[field] = "Importo non valido";
          else out[field] = n;
        }
      }
      Object.assign(options, out);
    }
    setErrors(errs);
    if (Object.keys(errs).length) return;
    const input: RiskProfileInput = {
      name: name.trim(),
      ...parsed,
      allowed_symbols: symbols,
      allowed_asset_classes: classes,
      allowed_markets: markets,
      short_allowed: short,
      description: description.trim() || null,
      day_close_limit_margin_pct: margin ?? DAY_MARGIN_DEFAULT,
      ...options,
    };
    if (profile) {
      const changes = profileChanges(profile, input);
      if (changes.length > 0 && (realNames.length > 0 || changes.some((c) => c.removed))) {
        setReview({ input, changes });
        return;
      }
    }
    send(input);
  }

  function send(input: RiskProfileInput) {
    save.mutate(
      { id: profile?.id ?? null, profile: input },
      {
        onSuccess: (saved) => {
          if (!saved.name_warning) return onClose();
          setReview(null);
          setNameWarning(saved.name_warning);
        },
      },
    );
  }

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{profile ? "Modifica profilo di rischio" : "Nuovo profilo di rischio"}</DialogTitle>
          <DialogDescription>Un limite vuoto significa nessun limite; un elenco di ammessi vuoto ammette tutto.</DialogDescription>
        </DialogHeader>
        {review && (
          <div className="space-y-4">
            <ProfileReview changes={review.changes} realNames={realNames} />
            {save.error && (
              <p role="alert" className="text-sm text-loss">
                {errorMessage(save.error)}
              </p>
            )}
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setReview(null)} disabled={save.isPending}>
                Indietro
              </Button>
              <Button type="button" variant={realNames.length > 0 ? "destructive" : "default"} onClick={() => send(review.input)} disabled={save.isPending}>
                Conferma e salva
              </Button>
            </DialogFooter>
          </div>
        )}
        {/* the fields stay in this component's state while the summary is shown */}
        {!review && (
        <form onSubmit={submit} className="grid gap-3 sm:grid-cols-2" noValidate>
          <div className="space-y-1.5 sm:col-span-2">
            <FormField label="Nome" error={fieldError("name")}>
              <Input value={name} onChange={(e) => setName(e.target.value)} autoFocus disabled={nameWarning !== null} />
            </FormField>
            <NameWarning warning={nameWarning} />
          </div>
          <div className="sm:col-span-2">
            <FormField label="Quando usarlo" error={fieldError("description")} hint={`Visibile agli agenti e nella scheda del portafoglio (${description.length}/${DESCRIPTION_MAX})`}>
              <textarea
                rows={3}
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                placeholder="Es. Mercati turbolenti: priorità a proteggere il capitale."
                className="flex w-full rounded-md border border-border bg-transparent px-3 py-2 text-sm"
              />
            </FormField>
          </div>
          {LIMITS.map(({ field, label }) => (
            <FormField key={field} label={label} error={fieldError(field)}>
              <Input value={limits[field]} inputMode="decimal" onChange={(e) => setLimits((l) => ({ ...l, [field]: e.target.value }))} />
            </FormField>
          ))}
          <div className="sm:col-span-2">
            <FormField label="Simboli ammessi" error={fieldError("allowed_symbols")} hint="Invio o virgola per aggiungere">
              <TagInput value={symbols} onChange={setSymbols} placeholder="AAPL" />
            </FormField>
          </div>
          <div className="sm:col-span-2">
            <FormField label="Classi di asset ammesse" error={fieldError("allowed_asset_classes")} hint="Azioni USA (us_equity), Azioni EU (eu_equity), Crypto (crypto), Forex (forex)">
              <TagInput value={classes} onChange={setClasses} placeholder="crypto" />
            </FormField>
          </div>
          <div className="sm:col-span-2">
            <FormField label="Mercati ammessi" error={fieldError("allowed_markets")}>
              <TagInput value={markets} onChange={setMarkets} placeholder="XNAS" />
            </FormField>
          </div>
          <FormField
            label="Margine del limite nella chiusura di sicurezza (%)"
            error={fieldError("day_close_limit_margin_pct")}
            hint={`Per il lavoro in giornata: prezzo del limite sotto l'ultimo scambio (da 0 a ${DAY_MARGIN_MAX}, predefinito 0,5)`}
          >
            <Input value={dayMargin} inputMode="decimal" onChange={(e) => setDayMargin(e.target.value)} />
          </FormField>
          {optionsOn && <OptionsFields enabled={optionsEnabled} setEnabled={setOptionsEnabled} values={optionValues} setValues={setOptionValues} fieldError={fieldError} />}
          <div className="flex items-center gap-2 sm:col-span-2">
            <input id="risk-short" type="checkbox" checked={short} onChange={(e) => setShort(e.target.checked)} className="h-4 w-4 accent-[rgb(var(--accent))]" />
            <label htmlFor="risk-short">Vendite allo scoperto consentite</label>
          </div>
          {generalError && (
            <p role="alert" className="text-sm text-loss sm:col-span-2">
              {generalError}
            </p>
          )}
          <DialogFooter className="sm:col-span-2">
            {nameWarning ? (
              <Button type="button" onClick={onClose}>
                Chiudi
              </Button>
            ) : (
              <>
                <Button type="button" variant="outline" onClick={onClose} disabled={save.isPending}>
                  Annulla
                </Button>
                <Button type="submit" disabled={save.isPending}>
                  Salva
                </Button>
              </>
            )}
          </DialogFooter>
        </form>
        )}
      </DialogContent>
    </Dialog>
  );
}

function ProfilesSection() {
  const { data, isLoading, isError } = useRiskProfiles();
  const [editing, setEditing] = useState<RiskProfile | "new" | null>(null);
  return (
    <Card>
      <CardHeader className="flex-row flex-wrap items-center justify-between gap-2 space-y-0">
        <CardTitle>Profili di rischio</CardTitle>
        <AdminOnly>
          <Button onClick={() => setEditing("new")}>
            <Plus />
            Nuovo profilo
          </Button>
        </AdminOnly>
      </CardHeader>
      <CardContent>
        {isError && <p className="mb-4 text-loss">Impossibile caricare i profili</p>}
        {isLoading && <p className="text-sm text-muted">Caricamento…</p>}
        {data && data.length === 0 && <p className="text-sm text-muted">Nessun profilo</p>}
        {data && data.length > 0 && (
          <ul aria-label="Profili di rischio" className="grid gap-3 lg:grid-cols-2">
            {data.map((p) => (
              <RiskProfileCard key={p.id} profile={p} onEdit={() => setEditing(p)} />
            ))}
          </ul>
        )}
      </CardContent>
      {editing && <ProfileDialog profile={editing === "new" ? null : editing} onClose={() => setEditing(null)} />}
    </Card>
  );
}

// --- interest rates --------------------------------------------------------------

const KIND_LABEL: Record<InterestKind, string> = { loan: "prestito (valuta)", borrow: "short (classe di asset)" };

/** API rates with annual_pct as it-IT input text. */
function toInputRates(rates: InterestRate[]): InterestRate[] {
  return rates.map((r) => ({ ...r, annual_pct: toInputDecimal(r.annual_pct) }));
}

function RatesEditor({ initial }: { initial: InterestRate[] }) {
  const [rows, setRows] = useState(() => toInputRates(initial));
  const [error, setError] = useState<string | null>(null);
  const save = useSaveInterestRates();
  const patch = (i: number, p: Partial<InterestRate>) => setRows((r) => r.map((x, j) => (j === i ? { ...x, ...p } : x)));

  function submit() {
    const out: InterestRate[] = [];
    for (const row of rows) {
      const pct = normalizeAmount(row.annual_pct);
      if (!row.key.trim() || pct === null) return setError("Chiave e tasso annuo devono essere validi");
      out.push({ kind: row.kind, key: row.key.trim(), annual_pct: pct });
    }
    if (!out.some((r) => r.kind === "loan" && r.key === "*")) return setError('Serve un tasso di ripiego per i prestiti (chiave "*")');
    setError(null);
    save.mutate(out, { onSuccess: (data) => { setRows(toInputRates(data)); toast.success("Tassi salvati"); } });
  }

  return (
    <div className="space-y-2">
      {rows.map((r, i) => (
        <div key={i} className="grid grid-cols-[1fr_1fr_1fr_auto] items-center gap-2">
          <select aria-label={`Tipo tasso ${i + 1}`} className={selectClass} value={r.kind} onChange={(e) => patch(i, { kind: e.target.value as InterestKind, key: "" })}>
            {(Object.keys(KIND_LABEL) as InterestKind[]).map((k) => (
              <option key={k} value={k}>
                {KIND_LABEL[k]}
              </option>
            ))}
          </select>
          <Input aria-label={`Chiave tasso ${i + 1}`} value={r.key} placeholder={r.kind === "loan" ? "EUR oppure *" : "crypto"} onChange={(e) => patch(i, { key: e.target.value })} />
          <Input aria-label={`Tasso annuo % ${i + 1}`} value={r.annual_pct} inputMode="decimal" onChange={(e) => patch(i, { annual_pct: e.target.value })} />
          <Button type="button" variant="outline" size="sm" aria-label={`Rimuovi tasso ${i + 1}`} onClick={() => setRows((x) => x.filter((_, j) => j !== i))}>
            Rimuovi
          </Button>
        </div>
      ))}
      {(error || save.error) && (
        <p role="alert" className="text-sm text-loss">
          {error ?? errorMessage(save.error)}
        </p>
      )}
      <div className="flex gap-2">
        <Button type="button" variant="outline" onClick={() => setRows((r) => [...r, { kind: "loan", key: "", annual_pct: "0" }])}>
          <Plus />
          Aggiungi tasso
        </Button>
        <Button type="button" onClick={submit} disabled={save.isPending}>
          Salva tassi
        </Button>
      </div>
    </div>
  );
}

function RatesSection() {
  const { data, isError } = useInterestRates();
  return (
    <Card className="mt-6">
      <CardHeader>
        <CardTitle>Tassi di interesse</CardTitle>
      </CardHeader>
      <CardContent>
        {isError && <p className="text-loss">Impossibile caricare i tassi</p>}
        {data && (
          <AdminFieldset>
            <RatesEditor initial={data} />
          </AdminFieldset>
        )}
      </CardContent>
    </Card>
  );
}

// --- app settings ----------------------------------------------------------------

function SettingsEditor({ initial }: { initial: AppSettings }) {
  const toText = (m: Record<string, number>) => Object.fromEntries(ASSET_CLASSES.map((c) => [c, String(m[c] ?? "")]));
  const [stale, setStale] = useState(() => toText(initial.stale_quote_s));
  const [spread, setSpread] = useState(() => toText(initial.default_spread_bps));
  const [error, setError] = useState<string | null>(null);
  const save = useSaveAppSettings();

  function submit() {
    const toInts = (m: Record<string, string>) => {
      const out: Record<string, number> = {};
      for (const c of ASSET_CLASSES) {
        if (!/^\d+$/.test(m[c].trim())) return null;
        out[c] = Number(m[c].trim());
      }
      return out;
    };
    const stale_quote_s = toInts(stale);
    const default_spread_bps = toInts(spread);
    if (!stale_quote_s || !default_spread_bps) return setError("Inserisci numeri interi per ogni classe");
    setError(null);
    save.mutate({ stale_quote_s, default_spread_bps }, { onSuccess: () => toast.success("Impostazioni salvate") });
  }

  return (
    <div className="space-y-3">
      <div className="grid grid-cols-[1fr_1fr_1fr] items-center gap-2 text-sm">
        <span className="font-medium">Classe di asset</span>
        <span className="font-medium">Quota vecchia dopo (s)</span>
        <span className="font-medium">Spread predefinito (bps)</span>
        {ASSET_CLASSES.map((c) => (
          <div key={c} className="contents">
            <span className="font-mono">{c}</span>
            <Input aria-label={`Quota vecchia ${c}`} value={stale[c]} inputMode="numeric" onChange={(e) => setStale((s) => ({ ...s, [c]: e.target.value }))} />
            <Input aria-label={`Spread ${c}`} value={spread[c]} inputMode="numeric" onChange={(e) => setSpread((s) => ({ ...s, [c]: e.target.value }))} />
          </div>
        ))}
      </div>
      {(error || save.error) && (
        <p role="alert" className="text-sm text-loss">
          {error ?? errorMessage(save.error)}
        </p>
      )}
      <Button type="button" onClick={submit} disabled={save.isPending}>
        Salva impostazioni
      </Button>
    </div>
  );
}

function SettingsSection() {
  const { data, isError } = useAppSettings();
  return (
    <Card className="mt-6">
      <CardHeader>
        <CardTitle>Quote vecchie e spread</CardTitle>
      </CardHeader>
      <CardContent>
        {isError && <p className="text-loss">Impossibile caricare le impostazioni</p>}
        {data && (
          <AdminFieldset>
            <SettingsEditor initial={data} />
          </AdminFieldset>
        )}
      </CardContent>
    </Card>
  );
}

export default function Risk() {
  return (
    <div>
      <PageHeader title="Rischio e margine">
        <KillSwitchButton />
      </PageHeader>
      <HaltSection />
      <ProfilesSection />
      <RatesSection />
      <SettingsSection />
    </div>
  );
}
