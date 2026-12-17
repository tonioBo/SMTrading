import { ChevronDown } from "lucide-react";
import { useId, useState } from "react";
import { toast } from "sonner";
import { usePatchConnector, usePriorities, useStreamStatus, useTestConnector, useConnectors } from "@/api/hooks/connectors";
import type { AssetClass, Connector, StreamStatus } from "@/api/types";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { FormField } from "@/components/FormField";
import { PageHeader } from "@/components/PageHeader";
import { PriorityCell } from "@/components/PriorityMatrix";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { errorDetail, errorMessage } from "@/lib/errors";
import { budgetText, buildConnectorPatch, isSecret } from "@/lib/connectorPatch";
import {
  CONNECTOR_GROUPS,
  alpacaBudgetWarning,
  capabilitySummary,
  connectorGroup,
  connectorStatus,
  keyFields,
  keyState,
  keyText,
  settingFields,
  sortConnectors,
  type StatusTone,
} from "@/lib/connectorView";
import { cn } from "@/lib/utils";
import { formatDateTime } from "@/lib/format";
import { AdminFieldset } from "@/components/AdminOnly";
import { QuotaBars } from "@/components/QuotaBars";

const ASSET_CLASS_LABELS: Record<AssetClass, string> = {
  us_equity: "Azioni USA",
  eu_equity: "Azioni UE",
  crypto: "Crypto",
  forex: "Forex",
  us_option: "Opzioni USA",
};
/** Field labels of a connector (the config key otherwise). */
const FIELD_LABELS: Record<string, Record<string, string>> = {
  etoro: { api_key: "Chiave API (x-api-key)", user_key: "Chiave utente (x-user-key)" },
  alpaca: { key_id: "Key ID", secret_key: "Secret Key", historical_feed: "Feed dello storico (facoltativo: sip = completo)" },
  revolutx: { api_key: "Chiave API", private_key_pem: "Chiave privata (PEM)" },
  fred: { api_key: "Chiave API (gratuita, da fred.stlouisfed.org)" },
  social_bluesky: {
    handle: "Handle (es. nome.bsky.social)",
    app_password: "App password (non la password dell'account)",
    pds_url: "Server PDS (facoltativo)",
  },
  local_llm: { base_url: "Indirizzo del modello (llama-swap sul PC di casa)", model: "Modello", timeout_s: "Attesa massima per notizia (secondi)" },
  smmesh: {
    project_key: "Chiave del progetto (dal pannello di SMMesh)",
    base_url:
      "Indirizzi dei nodi di partenza, separati da virgola: si usa il primo che risponde (facoltativo: http://host.docker.internal:8471)",
    node_name: "Nome del nodo del PC (facoltativo: DESKTOP-175KBOO)",
  },
};
const COMMON_FIELD_LABELS: Record<string, string> = { api_key: "Chiave API", ws_url: "Indirizzo WebSocket" };
const fieldLabel = (name: string, key: string) => FIELD_LABELS[name]?.[key] ?? COMMON_FIELD_LABELS[key] ?? key;
/** What a connector is, when its name alone does not say it. */
const CONNECTOR_DESCRIPTIONS: Record<string, string> = {
  rssnews: "Notizie crypto (CoinDesk, Cointelegraph)",
};
const ETORO_AUTH_URL = "https://api-portal.etoro.com/core/getting-started/authentication.md";

/** The pill and the card's left edge, per status. */
const TONE_PILL: Record<StatusTone, string> = {
  ok: "border-transparent bg-gain text-white",
  setup: "border-transparent bg-warn text-black",
  limited: "border-transparent bg-warn text-black",
  error: "border-transparent bg-loss text-white",
  off: "border-border bg-transparent text-muted",
  unknown: "border-border bg-card text-fg",
  soon: "border-dashed border-border bg-transparent text-muted",
};
const TONE_EDGE: Record<StatusTone, string> = {
  ok: "border-l-gain",
  setup: "border-l-warn",
  limited: "border-l-warn",
  error: "border-l-loss",
  off: "border-l-border",
  unknown: "border-l-border",
  soon: "border-l-border",
};

function EtoroGuide() {
  return (
    <p className="text-xs text-muted">
      Usa una chiave dedicata, ambiente Demo, permesso Read; non riusare le chiavi dei collegamenti eToro. Guida:{" "}
      <a className="underline" href={ETORO_AUTH_URL} target="_blank" rel="noreferrer">
        autenticazione eToro
      </a>
      .
    </p>
  );
}

function StatusPill({ connector }: { connector: Connector }) {
  const status = connectorStatus(connector);
  return (
    <Badge
      variant="outline"
      data-tone={status.tone}
      title={status.tone === "error" ? (connector.last_error ?? undefined) : undefined}
      className={cn("max-w-full gap-1 truncate font-medium", TONE_PILL[status.tone])}
    >
      {status.label}
      {status.reason && <span className="truncate font-normal">({status.reason})</span>}
    </Badge>
  );
}

/** Where `name` sits in the provider priorities: «Azioni USA · quote (2° di 2)». */
function priorityPlaces(name: string, priorities: { asset_class: AssetClass; capability: string; providers: string[] }[]): string[] {
  return priorities
    .filter((p) => p.providers.includes(name))
    .map((p) => {
      const at = p.providers.indexOf(name) + 1;
      const only = p.providers.length === 1 ? ", l'unico" : "";
      return `${ASSET_CLASS_LABELS[p.asset_class] ?? p.asset_class} · ${p.capability} (${at}° di ${p.providers.length}${only})`;
    });
}

/** Revisione 15/12 (2·I1): one tap switched a price source off at once, and the synthetic
 * stops of the real accounts live on the prices: off only after a confirmation that says
 * where the connector is used. On is immediate. */
function DisableConfirm({ connector, pending, error, errorDetail, onCancel, onConfirm }: {
  connector: Connector;
  pending: boolean;
  error: string | null;
  errorDetail: string | null;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  const priorities = usePriorities();
  const places = priorityPlaces(connector.name, priorities.data ?? []);
  return (
    <ConfirmDialog
      open
      onOpenChange={(o) => !o && onCancel()}
      title={`Spegnere ${connector.name}?`}
      description="Il connettore smette subito di fornire dati: chi lo usa passa al successivo nella priorità, se c'è."
      confirmLabel="Spegni"
      destructive
      pending={pending}
      error={error}
      errorDetail={errorDetail}
      onConfirm={onConfirm}
    >
      <div className="space-y-2 text-sm">
        {priorities.isError ? (
          <p className="text-warn">Non riesco a leggere le priorità dei fornitori: controlla prima di spegnere.</p>
        ) : places.length > 0 ? (
          <>
            <p>È nella priorità dei fornitori per:</p>
            <ul className="list-disc pl-5">
              {places.map((p) => (
                <li key={p}>{p}</li>
              ))}
            </ul>
          </>
        ) : (
          priorities.data && <p className="text-muted">Non è in nessuna priorità dei fornitori.</p>
        )}
        <p className="text-loss">Gli stop dei conti reali (REA, RIT) scattano sui prezzi: se questo connettore è la loro fonte e non c'è un successivo, restano senza prezzi.</p>
      </div>
    </ConfirmDialog>
  );
}

function ConnectorCard({ connector }: { connector: Connector }) {
  const patch = usePatchConnector();
  const [confirmOff, setConfirmOff] = useState(false);
  const test = useTestConnector();
  const [rate, setRate] = useState(String(connector.rate_limit_per_min ?? ""));
  const [hourly, setHourly] = useState(budgetText(connector, "per_hour"));
  const [daily, setDaily] = useState(budgetText(connector, "per_day"));
  const quota = connector.quota;
  const [fields, setFields] = useState<Record<string, string>>({});
  const [removed, setRemoved] = useState<Set<string>>(new Set());
  const [error, setError] = useState<string | null>(null);
  const [keysOpen, setKeysOpen] = useState(false);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const advancedId = useId();
  const keysId = useId();

  const secrets = keyFields(connector);
  const settings = settingFields(connector);
  const state = keyState(connector);
  const status = connectorStatus(connector);

  function save() {
    const { patch: body, error: err } = buildConnectorPatch(connector, { rate, fields, removed, hourly, daily });
    setError(err);
    if (err || Object.keys(body).length === 0) return;
    patch.mutate(
      { name: connector.name, patch: body },
      {
        onSuccess: () => {
          setFields({});
          setRemoved(new Set());
          setKeysOpen(false);
          patch.reset(); // drop the keys held in the mutation state
          toast.success(`Connettore ${connector.name} salvato`);
        },
      },
    );
  }

  const description = CONNECTOR_DESCRIPTIONS[connector.name] ?? connector.description ?? null;
  const summary = capabilitySummary(connector);

  function textField(key: string) {
    const stored = connector.config_masked[key];
    const secret = isSecret(connector, key);
    const label = fieldLabel(connector.name, key);
    return (
      <div key={key} className="flex items-end gap-2">
        <div className="min-w-0 flex-1">
          <FormField label={label}>
            <Input
              type={secret ? "password" : "text"}
              autoComplete="off"
              value={fields[key] ?? (secret ? "" : String(stored ?? ""))}
              placeholder={secret ? (removed.has(key) ? "(verrà rimosso)" : String(stored ?? "")) : undefined}
              disabled={removed.has(key)}
              onChange={(e) => setFields((f) => ({ ...f, [key]: e.target.value }))}
            />
          </FormField>
        </div>
        {secret && stored !== null && stored !== undefined && stored !== "" && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            aria-label={`Rimuovi ${label}`}
            onClick={() =>
              setRemoved((r) => {
                const next = new Set(r);
                if (next.has(key)) next.delete(key);
                else next.add(key);
                return next;
              })
            }
          >
            {removed.has(key) ? "Annulla" : "Rimuovi"}
          </Button>
        )}
      </div>
    );
  }

  const editing = keysOpen || advancedOpen;
  const message = error ?? (patch.error ? errorMessage(patch.error) : null);

  return (
    <Card
      aria-label={`Connettore ${connector.name}`}
      data-status={status.tone}
      className={cn("connector-card flex h-full flex-col border-l-4", TONE_EDGE[status.tone])}
    >
      <div className="flex items-start justify-between gap-3 p-4 pb-2">
        <div className="min-w-0">
          <h3 className="truncate text-base font-semibold leading-tight">{connector.name}</h3>
          <p className="mt-1 line-clamp-2 min-h-[2.5rem] text-sm text-muted" title={description ?? summary}>
            {description ?? summary}
          </p>
        </div>
        <Switch
          aria-label={`Attiva ${connector.name}`}
          checked={connector.enabled}
          disabled={!connector.implemented || patch.isPending}
          onCheckedChange={(enabled) => {
            if (enabled) patch.mutate({ name: connector.name, patch: { enabled } });
            else {
              patch.reset();
              setConfirmOff(true);
            }
          }}
        />
      </div>
      {confirmOff && (
        <DisableConfirm
          connector={connector}
          pending={patch.isPending}
          error={patch.error ? errorMessage(patch.error) : null}
          errorDetail={errorDetail(patch.error)}
          onCancel={() => setConfirmOff(false)}
          onConfirm={() => patch.mutate({ name: connector.name, patch: { enabled: false } }, { onSuccess: () => setConfirmOff(false) })}
        />
      )}

      <div className="flex-1 space-y-3 px-4 pb-3">
        <div className="flex min-h-[1.5rem] flex-wrap items-center gap-x-2 gap-y-1">
          <StatusPill connector={connector} />
          {connector.last_checked_at && (
            <span className="text-xs text-muted">verificato il {formatDateTime(connector.last_checked_at)}</span>
          )}
        </div>
        {description && summary && <p className="text-xs text-muted">{summary}</p>}

        {connector.implemented && state !== "none" && (
          <div className="flex min-h-[2rem] items-center justify-between gap-2 rounded-md bg-bg/60 px-3 py-1 text-sm" aria-label="Chiave">
            <span>
              <span className="text-muted">Chiave: </span>
              <span className={cn(state === "missing" || state === "partial" ? (connector.requires_key ? "text-warn" : "") : "")}>
                {keyText(connector)}
              </span>
            </span>
            {secrets.length > 0 && (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="h-7"
                aria-expanded={keysOpen}
                aria-controls={keysId}
                aria-label={`${state === "missing" ? "Inserisci" : "Cambia"} la chiave di ${connector.name}`}
                onClick={() => setKeysOpen((o) => !o)}
              >
                {keysOpen ? "Chiudi" : state === "missing" ? "Inserisci" : "Cambia"}
              </Button>
            )}
          </div>
        )}

        {keysOpen && (
          <div id={keysId} className="space-y-3 rounded-md border border-border p-3">
            {secrets.map(textField)}
            {connector.name === "etoro" && <EtoroGuide />}
            {connector.name === "alpaca" && <p className="text-xs text-muted">Le stesse chiavi del conto Alpaca (Paper va bene).</p>}
          </div>
        )}

        {advancedOpen && (
          <div id={advancedId} className="space-y-3 rounded-md border border-border p-3" aria-label={`Avanzate ${connector.name}`}>
            {settings.map(textField)}
            <FormField label="Limite richieste al minuto">
              <Input value={rate} inputMode="numeric" onChange={(e) => setRate(e.target.value)} />
            </FormField>
            {quota && (
              <div className="space-y-2">
                <div className="grid grid-cols-2 gap-2">
                  <FormField label="Quota oraria">
                    <Input
                      value={hourly}
                      inputMode="numeric"
                      placeholder={quota.defaults.per_hour ? `predefinita ${quota.defaults.per_hour}` : "nessuna"}
                      onChange={(e) => setHourly(e.target.value)}
                    />
                  </FormField>
                  <FormField label="Quota giornaliera">
                    <Input
                      value={daily}
                      inputMode="numeric"
                      placeholder={quota.defaults.per_day ? `predefinita ${quota.defaults.per_day}` : "nessuna"}
                      onChange={(e) => setDaily(e.target.value)}
                    />
                  </FormField>
                </div>
                <QuotaBars name={connector.name} quota={quota} />
                {quota.demoted_reason === "429" && (
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={patch.isPending}
                    onClick={() => patch.mutate({ name: connector.name, patch: { clear_quota_block: true } })}
                  >
                    Riattiva subito
                  </Button>
                )}
                <p className="text-xs text-muted">
                  Vuoto: valore predefinito; 0: nessuna quota. Oltre il 90% della quota il fornitore viene usato per ultimo fino al reset (giornaliero alle 00:00 UTC).
                  Quote {quota.note}.
                </p>
              </div>
            )}
            {connector.last_error && <p className="break-words text-xs text-loss">Ultimo errore: {connector.last_error}</p>}
          </div>
        )}

        {message && (
          <p role="alert" className="text-sm text-loss">
            {message}
          </p>
        )}
        {test.data && (
          <p role="status" className={test.data.ok ? "text-sm text-gain" : "text-sm text-loss"}>
            {test.data.ok ? "Connessione riuscita" : `Prova non riuscita: ${test.data.error ?? "errore sconosciuto"}`}
          </p>
        )}
        {test.error && (
          <p role="alert" className="text-sm text-loss">
            {errorMessage(test.error)}
          </p>
        )}
      </div>

      {connector.implemented && (
        <div className="flex items-center gap-2 border-t border-border px-4 py-2.5">
          <Button
            type="button"
            size="sm"
            variant="outline"
            aria-label={`Prova ${connector.name}`}
            onClick={() => test.mutate(connector.name)}
            disabled={test.isPending}
          >
            {test.isPending ? "Prova…" : "Prova"}
          </Button>
          {editing && (
            <Button type="button" size="sm" onClick={save} disabled={patch.isPending}>
              Salva
            </Button>
          )}
          <Button
            type="button"
            size="sm"
            variant="ghost"
            className="ml-auto gap-1 text-muted"
            aria-expanded={advancedOpen}
            aria-controls={advancedId}
            onClick={() => setAdvancedOpen((o) => !o)}
          >
            Avanzate
            <ChevronDown aria-hidden className={cn("h-4 w-4 transition-transform motion-reduce:transition-none", advancedOpen && "rotate-180")} />
          </Button>
        </div>
      )}
    </Card>
  );
}

function ConnectorGroup({ id, title, hint, connectors }: { id: string; title: string; hint: string; connectors: Connector[] }) {
  const active = connectors.filter((c) => c.enabled).length;
  const headingId = `connettori-${id}`;
  return (
    <section aria-labelledby={headingId} className="mt-8 first:mt-2">
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 border-b border-border pb-2">
        <div>
          <h2 id={headingId} className="text-lg font-semibold">
            {title}
          </h2>
          <p className="text-sm text-muted">{hint}</p>
        </div>
        <p className="text-sm text-muted">
          <span className="num text-fg">{active}</span> attivi su <span className="num">{connectors.length}</span>
        </p>
      </div>
      <div data-testid={`gruppo-${id}`} className="grid items-stretch gap-4 sm:grid-cols-2 xl:grid-cols-3">
        {connectors.map((c) => (
          <AdminFieldset key={c.name} className="h-full">
            <ConnectorCard connector={c} />
          </AdminFieldset>
        ))}
      </div>
    </section>
  );
}

const STATE_VARIANT: Record<string, "default" | "warning" | "destructive"> = {
  connected: "default",
  connecting: "warning",
  backoff: "destructive",
};
const STATE_LABEL: Record<string, string> = { connected: "Connesso", connecting: "In connessione", backoff: "In attesa di riconnessione" };

function StreamSection({ status }: { status: StreamStatus | undefined }) {
  const streams = Object.entries(status?.streams ?? {});
  return (
    <Card className="mt-6">
      <CardHeader>
        <CardTitle>Stato dello streaming</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        {status && !status.available && <p className="text-warn">Stato dello streaming non disponibile (worker fermo?)</p>}
        <p>
          Simboli seguiti: <span className="num">{status?.tracked.length ?? 0}</span>
          {status?.tracked.length ? ` (${status.tracked.join(", ")})` : ""}
        </p>
        {streams.length === 0 ? (
          <p className="text-muted">Nessuno stream attivo</p>
        ) : (
          <ul className="space-y-1">
            {streams.map(([key, s]) => (
              <li key={key} className="flex flex-wrap items-center gap-2">
                <span className="font-medium">{key}</span>
                <Badge variant={STATE_VARIANT[s.state] ?? "secondary"}>{STATE_LABEL[s.state] ?? s.state}</Badge>
                <span className="text-xs text-muted">{s.symbols.join(", ")}</span>
                {s.note && <span className="w-full text-xs text-warn">{s.note}</span>}
              </li>
            ))}
          </ul>
        )}
        <p>In polling: {status?.polling.length ? status.polling.join(", ") : "nessuno"}</p>
      </CardContent>
    </Card>
  );
}

function PrioritySection() {
  const { data, isError } = usePriorities();
  const cells = (data ?? []).filter((p) => p.providers.length > 0);
  const capabilities = [...new Set(cells.map((p) => p.capability))];
  const classes = [...new Set(cells.map((p) => p.asset_class))];
  return (
    <Card className="mt-6">
      <CardHeader>
        <CardTitle>Priorità dei provider</CardTitle>
        <p className="text-sm text-muted">Trascina (o usa le frecce) per cambiare l&apos;ordine di preferenza; poi salva la cella.</p>
      </CardHeader>
      <CardContent>
        {isError && <p className="text-loss">Impossibile caricare le priorità</p>}
        <div className="space-y-6">
          {classes.map((ac) => (
            <section key={ac} aria-label={ASSET_CLASS_LABELS[ac] ?? ac}>
              <h3 className="mb-2 font-medium">{ASSET_CLASS_LABELS[ac] ?? ac}</h3>
              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                {capabilities.map((cap) => {
                  const cell = cells.find((p) => p.asset_class === ac && p.capability === cap);
                  return cell ? (
                    <div key={cap}>
                      <p className="mb-1 text-xs uppercase text-muted">{cap}</p>
                      <AdminFieldset>
                        <PriorityCell priority={cell} />
                      </AdminFieldset>
                    </div>
                  ) : null;
                })}
              </div>
            </section>
          ))}
        </div>
      </CardContent>
    </Card>
  );
}

export default function Connectors() {
  const { data, isLoading, isError } = useConnectors();
  const stream = useStreamStatus();
  const alpacaWarning = alpacaBudgetWarning(data ?? []);
  return (
    <div>
      <PageHeader title="Connettori" />
      {isError && <p className="text-loss">Impossibile caricare i connettori</p>}
      {alpacaWarning && <p className="mb-3 text-sm text-warn">{alpacaWarning}</p>}
      {isLoading && <p className="text-muted">Caricamento…</p>}
      {CONNECTOR_GROUPS.map((g) => {
        const list = sortConnectors((data ?? []).filter((c) => connectorGroup(c) === g.id));
        return list.length ? <ConnectorGroup key={g.id} {...g} connectors={list} /> : null;
      })}
      <PrioritySection />
      <StreamSection status={stream.data} />
    </div>
  );
}
