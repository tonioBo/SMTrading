import { useState } from "react";
import { toast } from "sonner";
import { usePatchConnector, usePriorities, useStreamStatus, useTestConnector, useConnectors } from "@/api/hooks/connectors";
import type { AssetClass, Connector, StreamStatus } from "@/api/types";
import { FormField } from "@/components/FormField";
import { PageHeader } from "@/components/PageHeader";
import { PriorityCell } from "@/components/PriorityMatrix";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { errorMessage } from "@/lib/errors";
import { budgetText, buildConnectorPatch, emptyFields, isScalar, isSecret } from "@/lib/connectorPatch";
import { formatDateTime } from "@/lib/format";
import { AdminFieldset } from "@/components/AdminOnly";
import { QuotaBars } from "@/components/QuotaBars";

const ASSET_CLASS_LABELS: Record<AssetClass, string> = {
  us_equity: "Azioni USA",
  eu_equity: "Azioni UE",
  crypto: "Crypto",
  forex: "Forex",
};
const HEALTH_LABELS: Record<string, string> = { ok: "Operativo", error: "Errore", limited: "Quota esaurita (passa ad altre fonti)", unknown: "Non verificato" };
/** Field labels of a connector (the config key otherwise). */
const FIELD_LABELS: Record<string, Record<string, string>> = {
  etoro: { api_key: "Chiave API (x-api-key)", user_key: "Chiave utente (x-user-key)" },
  alpaca: { key_id: "Key ID", secret_key: "Secret Key", historical_feed: "Feed dello storico (facoltativo: sip = completo)" },
  revolutx: { api_key: "Chiave API", private_key_pem: "Chiave privata (PEM)" },
  fred: { api_key: "Chiave API (gratuita, da fred.stlouisfed.org)" },
};
/** What a connector is, when its name alone does not say it. */
const CONNECTOR_DESCRIPTIONS: Record<string, string> = {
  rssnews: "Notizie crypto (CoinDesk, Cointelegraph)",
};
const ETORO_AUTH_URL = "https://api-portal.etoro.com/core/getting-started/authentication.md";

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

function ConnectorCard({ connector }: { connector: Connector }) {
  const patch = usePatchConnector();
  const test = useTestConnector();
  const [rate, setRate] = useState(String(connector.rate_limit_per_min ?? ""));
  const [hourly, setHourly] = useState(budgetText(connector, "per_hour"));
  const [daily, setDaily] = useState(budgetText(connector, "per_day"));
  const quota = connector.quota;
  const [fields, setFields] = useState<Record<string, string>>({});
  const [removed, setRemoved] = useState<Set<string>>(new Set());
  const [error, setError] = useState<string | null>(null);

  // the stored keys plus the fields to show even when empty (config_fields, api_key)
  const keys = [...Object.keys(connector.config_masked).filter((k) => isScalar(connector.config_masked[k])), ...emptyFields(connector)];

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
          patch.reset(); // drop the keys held in the mutation state
          toast.success(`Connettore ${connector.name} salvato`);
        },
      },
    );
  }

  const description = CONNECTOR_DESCRIPTIONS[connector.name] ?? connector.description;

  return (
    <Card aria-label={`Connettore ${connector.name}`}>
      <CardHeader className="flex-row items-start justify-between gap-2 space-y-0">
        <div>
          <CardTitle className="text-base">{connector.name}</CardTitle>
          {description && <p className="mt-1 text-sm">{description}</p>}
          <p className="mt-1 text-xs text-muted">{connector.capabilities.join(", ") || "—"}</p>
        </div>
        <div className="flex items-center gap-2">
          {!connector.implemented && <Badge variant="outline">Disponibile prossimamente</Badge>}
          {connector.data_source && <Badge variant="outline">Fonte dati per gli agenti</Badge>}
          <Switch
            aria-label={`Attiva ${connector.name}`}
            checked={connector.enabled}
            disabled={!connector.implemented || patch.isPending}
            onCheckedChange={(enabled) => patch.mutate({ name: connector.name, patch: { enabled } })}
          />
        </div>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <Badge variant={connector.health_status === "ok" ? "default" : connector.health_status === "error" ? "destructive" : "secondary"}>
            {HEALTH_LABELS[connector.health_status] ?? connector.health_status}
          </Badge>
          {connector.last_checked_at && <span className="text-xs text-muted">verificato il {formatDateTime(connector.last_checked_at)}</span>}
        </div>
        {connector.last_error && <p className="text-xs text-loss">Ultimo errore: {connector.last_error}</p>}

        {connector.implemented && (
          <>
            {keys.map((key) => {
              const stored = connector.config_masked[key];
              const secret = isSecret(connector, key);
              const label = FIELD_LABELS[connector.name]?.[key] ?? key;
              return (
                <div key={key} className="flex items-end gap-2">
                  <div className="flex-1">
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
                      aria-label={`Rimuovi ${key}`}
                      onClick={() =>
                        setRemoved((r) => {
                          const next = new Set(r);
                          if (next.has(key)) next.delete(key);
                          else next.add(key);
                          return next;
                        })
                      }
                    >
                      {removed.has(key) ? "Annulla rimozione" : "Rimuovi"}
                    </Button>
                  )}
                </div>
              );
            })}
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
            {connector.name === "etoro" && <EtoroGuide />}
            {connector.name === "alpaca" && (
              <p className="text-xs text-muted">Le stesse chiavi del conto Alpaca (Paper va bene).</p>
            )}
          </>
        )}

        {(error ?? (patch.error ? errorMessage(patch.error) : null)) && (
          <p role="alert" className="text-sm text-loss">
            {error ?? errorMessage(patch.error)}
          </p>
        )}
        {test.data && (
          <p role="status" className={test.data.ok ? "text-sm text-gain" : "text-sm text-loss"}>
            {test.data.ok ? "Connessione riuscita" : `Test fallito: ${test.data.error ?? "errore sconosciuto"}`}
          </p>
        )}
        {test.error && (
          <p role="alert" className="text-sm text-loss">
            {errorMessage(test.error)}
          </p>
        )}
        {connector.implemented && (
          <div className="flex gap-2">
            <Button type="button" size="sm" onClick={save} disabled={patch.isPending}>
              Salva
            </Button>
            <Button type="button" size="sm" variant="outline" onClick={() => test.mutate(connector.name)} disabled={test.isPending}>
              Testa connessione
            </Button>
          </div>
        )}
      </CardContent>
    </Card>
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
  return (
    <div>
      <PageHeader title="Connettori" />
      {isError && <p className="text-loss">Impossibile caricare i connettori</p>}
      {isLoading && <p className="text-muted">Caricamento…</p>}
      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        {data?.map((c) => (
          <AdminFieldset key={c.name}>
            <ConnectorCard connector={c} />
          </AdminFieldset>
        ))}
      </div>
      <PrioritySection />
      <StreamSection status={stream.data} />
    </div>
  );
}
