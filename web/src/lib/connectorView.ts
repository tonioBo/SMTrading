import type { Connector } from "@/api/types";
import { emptyFields, isScalar, isSecret } from "@/lib/connectorPatch";

/** The page's groups, in display order. */
export type ConnectorGroupId = "market" | "news" | "sources";

export const CONNECTOR_GROUPS: { id: ConnectorGroupId; title: string; hint: string }[] = [
  {
    id: "market",
    title: "Prezzi di mercato",
    hint: "Quotazioni, storico e streaming usati dai portafogli; l'ordine di preferenza si cambia in «Priorità dei provider».",
  },
  { id: "news", title: "Notizie", hint: "Notizie di mercato lette dal portale e dagli agenti." },
  {
    id: "sources",
    title: "Fonti dati per gli agenti",
    hint: "Dati economici e di mercato che gli agenti consultano in sola lettura.",
  },
];

/** Where a connector goes, from what the server says it is: a data source of the agents' tools,
 * a provider that gives only news, or a market-data provider. */
export function connectorGroup(c: Connector): ConnectorGroupId {
  if (c.data_source) return "sources";
  if (c.capabilities.length > 0 && c.capabilities.every((cap) => cap === "news")) return "news";
  return "market";
}

const CAPABILITY_LABELS: Record<string, string> = {
  quote: "prezzi",
  bars: "storico",
  stream: "streaming",
  news: "notizie",
  fx: "cambi",
  search: "ricerca titoli",
  fundamentals: "fondamentali",
};
const ASSET_CLASS_LABELS: Record<string, string> = {
  us_equity: "azioni USA",
  eu_equity: "azioni UE",
  crypto: "crypto",
  forex: "forex",
  us_option: "opzioni USA",
};

const capitalize = (s: string) => (s ? s[0].toUpperCase() + s.slice(1) : s);

/** «Prezzi, storico e streaming di azioni USA e crypto» from the capabilities and asset classes. */
export function capabilitySummary(c: Connector): string {
  const order = Object.keys(CAPABILITY_LABELS);
  const caps = [...c.capabilities]
    .sort((a, b) => (order.indexOf(a) + 1 || 99) - (order.indexOf(b) + 1 || 99))
    .map((x) => CAPABILITY_LABELS[x] ?? x);
  const classes = c.asset_classes.map((x) => ASSET_CLASS_LABELS[x] ?? x);
  const list = (items: string[]) => (items.length < 2 ? items.join("") : `${items.slice(0, -1).join(", ")} e ${items.at(-1)}`);
  if (!caps.length) return "";
  return capitalize(classes.length ? `${list(caps)} di ${list(classes)}` : list(caps));
}

/** The scalar fields the card shows: the stored ones and those to show even when empty. */
function scalarFields(c: Connector): string[] {
  const stored = Object.keys(c.config_masked).filter((k) => isScalar(c.config_masked[k]));
  return [...new Set([...stored, ...emptyFields(c)])];
}

/** The key panel's fields: every required field (secret or not, e.g. Bluesky's handle) and the other secrets. */
export function keyFields(c: Connector): string[] {
  const required = c.required_fields ?? [];
  const secrets = scalarFields(c).filter((k) => isSecret(c, k) && !required.includes(k));
  return [...required, ...secrets];
}

/** The other (optional, non secret, scalar) fields: technical settings such as Alpaca's historical feed. */
export function settingFields(c: Connector): string[] {
  const required = c.required_fields ?? [];
  return scalarFields(c).filter((k) => !isSecret(c, k) && !required.includes(k));
}

const isSet = (v: unknown) => v !== null && v !== undefined && v !== "";

export type KeyState = "none" | "set" | "partial" | "missing";

/** none: the connector has no key; set / partial / missing: how many of its keys are stored. */
export function keyState(c: Connector): KeyState {
  const fields = keyFields(c);
  if (!fields.length) return "none";
  const stored = fields.filter((k) => isSet(c.config_masked[k])).length;
  return stored === fields.length ? "set" : stored === 0 ? "missing" : "partial";
}

export function keyText(c: Connector): string {
  const state = keyState(c);
  const fields = keyFields(c);
  const optional = !c.requires_key;
  if (state === "none") return "Non serve";
  if (state === "set") return fields.length > 1 ? "Impostate" : "Impostata";
  if (state === "partial") {
    const stored = fields.filter((k) => isSet(c.config_masked[k])).length;
    return `${stored} di ${fields.length} impostate`;
  }
  return optional ? "Facoltativa, non impostata" : fields.length > 1 ? "Mancanti" : "Mancante";
}

export type StatusTone = "ok" | "setup" | "error" | "limited" | "off" | "unknown" | "soon";

export interface ConnectorStatus {
  tone: StatusTone;
  label: string;
  /** a short reason (the last error, cut) */
  reason?: string;
}

const REASON_MAX = 60;
const shorten = (s: string) => (s.length > REASON_MAX ? `${s.slice(0, REASON_MAX - 1).trimEnd()}…` : s);

/** One pill per connector: what the owner must know first. */
export function connectorStatus(c: Connector): ConnectorStatus {
  if (!c.implemented) return { tone: "soon", label: "Disponibile prossimamente" };
  if (!c.enabled) return { tone: "off", label: "Disattivato" };
  if (c.requires_key && keyState(c) !== "set") return { tone: "setup", label: "Da configurare", reason: "chiave mancante" };
  if (c.health_status === "error")
    return { tone: "error", label: "Errore", reason: c.last_error ? shorten(c.last_error) : undefined };
  if (c.health_status === "limited" || c.quota?.demoted) return { tone: "limited", label: "Quota esaurita" };
  if (c.health_status === "ok") return { tone: "ok", label: "Operativo" };
  return { tone: "unknown", label: "Non verificato" };
}

/** Implemented first, then the active ones, then by name. */
export function sortConnectors(list: Connector[]): Connector[] {
  return [...list].sort(
    (a, b) =>
      Number(b.implemented) - Number(a.implemented) || Number(b.enabled) - Number(a.enabled) || a.name.localeCompare(b.name),
  );
}

/** Alpaca counts 200 data requests a minute per account, over every data API: the stock
 * connector and the options one share it (spec opzioni §2). Null when the options
 * connector is off or the two limits fit. */
const ALPACA_ACCOUNT_LIMIT = 200;
const ALPACA_DEFAULT_RATES: Record<string, number> = { alpaca: 200, alpaca_options: 30 };

export function alpacaBudgetWarning(list: Connector[]): string | null {
  const options = list.find((c) => c.name === "alpaca_options");
  if (!options?.enabled) return null;
  const parts = ["alpaca", "alpaca_options"].map((name) => {
    const c = list.find((x) => x.name === name);
    return [name, c?.rate_limit_per_min ?? ALPACA_DEFAULT_RATES[name]] as const;
  });
  const total = parts.reduce((s, [, r]) => s + r, 0);
  if (total <= ALPACA_ACCOUNT_LIMIT) return null;
  return `Alpaca conta ${ALPACA_ACCOUNT_LIMIT} richieste al minuto per conto: ${parts
    .map(([n, r]) => `${n} (${r})`)
    .join(" + ")} = ${total}`;
}
