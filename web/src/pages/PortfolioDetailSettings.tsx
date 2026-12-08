import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { usePatchPortfolio, useRiskProfiles } from "@/api/hooks/portfolios";
import { useAppSettings } from "@/api/hooks/risk";
import type { Portfolio } from "@/api/types";
import { AdminOnly } from "@/components/AdminOnly";
import { FormField, selectClass } from "@/components/FormField";
import { AutoBrakesSettings } from "@/components/AutoBrakesSettings";
import { IntradaySettings } from "@/components/IntradaySettings";
import { NameWarning } from "@/components/NameWarning";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { errorField, errorMessage } from "@/lib/errors";
import { buildPortfolioPatch, initialForm, PORTFOLIO_FIELDS as FIELDS, type PortfolioField as Field, type PortfolioForm as Form } from "@/lib/portfolioPatch";
import { CODE_HINT } from "@/lib/portfolioCode";
import { timezones } from "@/lib/timezones";

function SettingsForm({
  portfolio,
  nameWarning,
  onSaved,
}: {
  portfolio: Portfolio;
  nameWarning: string | null;
  onSaved: (saved: Portfolio) => void;
}) {
  const [form, setForm] = useState<Form>(() => initialForm(portfolio));
  const [errors, setErrors] = useState<Partial<Record<Field, string>>>({});
  const patch = usePatchPortfolio(portfolio.id);
  const profiles = useRiskProfiles();
  const selectedProfile = profiles.data?.find((p) => p.id === form.risk_profile_id);
  const serverField = errorField(patch.error) as Field | null;
  const fieldError = (f: Field) => errors[f] ?? (patch.error && serverField === f ? errorMessage(patch.error) : null);
  const generalError = patch.error && !(serverField && FIELDS.includes(serverField)) ? errorMessage(patch.error) : null;
  const set = (f: Field) => (e: { target: { value: string } }) => setForm((cur) => ({ ...cur, [f]: e.target.value }));
  const { patch: body, errors: invalid } = buildPortfolioPatch(portfolio, form);
  // an invalid change counts too: saving shows its error
  const dirty = Object.keys(body).length > 0 || Object.keys(invalid).length > 0;

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    const built = buildPortfolioPatch(portfolio, form);
    setErrors(built.errors);
    if (Object.keys(built.errors).length > 0 || Object.keys(built.patch).length === 0) return;
    patch.mutate(built.patch, {
      onSuccess: (saved) => {
        onSaved(saved);
        toast.success("Impostazioni salvate");
      },
    });
  }

  return (
    <form onSubmit={onSubmit} className="grid gap-4 sm:grid-cols-2" noValidate aria-label="Impostazioni del portafoglio">
      <div className="space-y-1.5">
        <FormField label="Nome" error={fieldError("name")}>
          <Input value={form.name} onChange={set("name")} maxLength={128} />
        </FormField>
        <NameWarning warning={nameWarning} />
      </div>
      <FormField label="Codice (per gli agenti)" error={fieldError("code")} hint={CODE_HINT}>
        <Input value={form.code} onChange={set("code")} maxLength={6} />
      </FormField>
      <FormField label="Leva" error={fieldError("leverage")} hint="da 1 a 10">
        <Input value={form.leverage} onChange={set("leverage")} inputMode="decimal" />
      </FormField>
      <FormField label="Margine di mantenimento (%)" error={fieldError("maintenance_margin_pct")}>
        <Input value={form.maintenance_margin_pct} onChange={set("maintenance_margin_pct")} inputMode="decimal" />
      </FormField>
      <FormField label="Soglia di avviso (%)" error={fieldError("warning_margin_pct")} hint="maggiore del mantenimento, al massimo 100">
        <Input value={form.warning_margin_pct} onChange={set("warning_margin_pct")} inputMode="decimal" />
      </FormField>
      <FormField label="Slippage (bps)" error={fieldError("slippage_bps")}>
        <Input value={form.slippage_bps} onChange={set("slippage_bps")} inputMode="numeric" />
      </FormField>
      <div>
      <FormField label="Profilo di rischio" error={fieldError("risk_profile_id")}>
        <select className={selectClass} value={form.risk_profile_id} onChange={set("risk_profile_id")}>
          <option value="">Nessuno</option>
          {profiles.data?.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </select>
      </FormField>
        {selectedProfile?.description && (
          <p data-testid="risk-profile-description" className="mt-1.5 text-xs text-muted">
            {selectedProfile.description}
          </p>
        )}
      </div>
      <FormField label="Fuso orario" error={fieldError("timezone")}>
        <select className={selectClass} value={form.timezone} onChange={set("timezone")}>
          {timezones(portfolio.timezone).map((z) => (
            <option key={z} value={z}>
              {z}
            </option>
          ))}
        </select>
      </FormField>
      {generalError && (
        <p role="alert" className="text-sm text-loss sm:col-span-2">
          {generalError}
        </p>
      )}
      <div className="flex gap-2 sm:col-span-2">
        <Button type="submit" disabled={patch.isPending || !dirty}>
          Salva impostazioni
        </Button>
        <Button
          type="button"
          variant="outline"
          disabled={patch.isPending || !dirty}
          onClick={() => {
            setForm(initialForm(portfolio));
            setErrors({});
            patch.reset();
          }}
        >
          Annulla modifiche
        </Button>
      </div>
    </form>
  );
}

/**
 * «Conteggiato nei totali e negli obiettivi complessivi» (`in_totals`), saved on change:
 * unchecked, the portfolio stays in the dashboard «Equity totale» but is left out of the
 * total goals / piano and of the «Totale (obiettivi)» line. The API refuses re-counting a portfolio already under its own piano
 * while a total piano is active: its message is shown.
 */
function InTotalsToggle({ portfolio }: { portfolio: Portfolio }) {
  const patch = usePatchPortfolio(portfolio.id);
  const checked = portfolio.in_totals !== false;
  return (
    <div className="mt-4 space-y-1.5 border-t border-border pt-4">
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={checked}
          disabled={patch.isPending}
          onChange={(e) =>
            patch.mutate(
              { in_totals: e.target.checked },
              { onSuccess: () => toast.success(e.target.checked ? "Conteggiato nei totali" : "Escluso dai totali") },
            )
          }
          className="h-4 w-4 accent-[rgb(var(--accent))]"
        />
        Conteggiato nei totali e negli obiettivi complessivi
      </label>
      <p className="text-xs text-muted">Se tolto, il portafoglio resta nell'equity totale della dashboard ma non entra negli obiettivi complessivi, nel piano sul totale né nella linea «Totale (obiettivi)» dell'andamento.</p>
      {patch.error && (
        <p role="alert" className="text-sm text-loss">
          {errorMessage(patch.error)}
        </p>
      )}
    </div>
  );
}

/**
 * «Dati al Sestante anche fuori dai totali» (`neurograph_export`), saved on change; only for
 * a portfolio outside the totals (those in the totals always go): its rows are tagged
 * «prova_intraday» in the nightly export.
 */
function NeurographExportToggle({ portfolio }: { portfolio: Portfolio }) {
  const patch = usePatchPortfolio(portfolio.id);
  const checked = portfolio.neurograph_export === true;
  return (
    <div className="mt-4 space-y-1.5 border-t border-border pt-4">
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={checked}
          disabled={patch.isPending}
          onChange={(e) =>
            patch.mutate(
              { neurograph_export: e.target.checked },
              { onSuccess: () => toast.success(e.target.checked ? "Dati inviati al Sestante" : "Dati non più inviati al Sestante") },
            )
          }
          className="h-4 w-4 accent-[rgb(var(--accent))]"
        />
        Dati al Sestante anche fuori dai totali
      </label>
      <p className="text-xs text-muted">Decisioni, ordini ed esecuzioni di questo portafoglio vanno all'invio notturno al Sestante, segnati «prova_intraday».</p>
      {patch.error && (
        <p role="alert" className="text-sm text-loss">
          {errorMessage(patch.error)}
        </p>
      )}
    </div>
  );
}

/** eToro and Trading 212 have no options in their API (spec opzioni §10). */
export function optionsLinkRefusal(brokerKind: string | null | undefined): string | null {
  if (!brokerKind || brokerKind.startsWith("alpaca")) return null;
  return "il broker collegato non ha opzioni: le opzioni non si possono ammettere";
}

/** «Opzioni ammesse» (`options_enabled`), saved on change; shown only with the options
 * system switch on (or while still on here, to switch it off). */
function OptionsToggle({ portfolio }: { portfolio: Portfolio }) {
  const settings = useAppSettings();
  const patch = usePatchPortfolio(portfolio.id);
  const checked = portfolio.options_enabled === true;
  if (settings.data?.options?.on !== true && !checked) return null;
  const refusal = checked ? null : optionsLinkRefusal(portfolio.broker_kind);
  return (
    <div className="mt-4 space-y-1.5 border-t border-border pt-4">
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={checked}
          disabled={patch.isPending || refusal !== null}
          onChange={(e) =>
            patch.mutate(
              { options_enabled: e.target.checked },
              { onSuccess: () => toast.success(e.target.checked ? "Opzioni ammesse" : "Opzioni non più ammesse") },
            )
          }
          className="h-4 w-4 accent-[rgb(var(--accent))]"
        />
        Opzioni ammesse
      </label>
      <p className="text-xs text-muted">
        {refusal ?? "Serve anche un profilo di rischio che ammetta le opzioni. Togliendolo, le opzioni aperte si possono solo chiudere."}
      </p>
      {patch.error && (
        <p role="alert" className="text-sm text-loss">
          {errorMessage(patch.error)}
        </p>
      )}
    </div>
  );
}

export function PortfolioSettings({ portfolio }: { portfolio: Portfolio }) {
  // remount with the saved values once the portfolio is refetched after a save
  const key = FIELDS.map((f) => initialForm(portfolio)[f]).join("\u0000");
  // kept across that remount: the warning of the last save
  const [nameWarning, setNameWarning] = useState<string | null>(null);
  return (
    <Card>
      <CardHeader>
        <CardTitle>Impostazioni del portafoglio</CardTitle>
      </CardHeader>
      <CardContent>
        <SettingsForm
          key={key}
          portfolio={portfolio}
          nameWarning={nameWarning}
          onSaved={(saved) => setNameWarning(saved.name_warning ?? null)}
        />
        {portfolio.twin_of_id ? (
          <p className="mt-4 border-t border-border pt-4 text-sm text-muted">
            Gemello senza agenti: applica da solo le strategie approvate per il suo originale, sul broker simulato. Resta fuori
            dai totali e dagli obiettivi; nessun agente e nessun conto broker possono esservi collegati.
          </p>
        ) : (
          <>
            <InTotalsToggle portfolio={portfolio} />
            {portfolio.in_totals === false && (
              <AdminOnly>
                <NeurographExportToggle portfolio={portfolio} />
              </AdminOnly>
            )}
          </>
        )}
        <AdminOnly>
          {portfolio.options_enabled !== undefined && !portfolio.twin_of_id && <OptionsToggle portfolio={portfolio} />}
          <IntradaySettings portfolio={portfolio} />
          <AutoBrakesSettings portfolio={portfolio} />
        </AdminOnly>
      </CardContent>
    </Card>
  );
}
