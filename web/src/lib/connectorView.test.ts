import { describe, expect, it } from "vitest";
import type { Connector } from "@/api/types";
import { alpacaBudgetWarning, capabilitySummary, connectorGroup, connectorStatus, keyState, keyText } from "@/lib/connectorView";

const c = (over: Partial<Connector>): Connector => ({
  name: "x",
  enabled: true,
  requires_key: false,
  capabilities: ["quote"],
  asset_classes: ["crypto"],
  implemented: true,
  config_masked: {},
  config_fields: [],
  secret_keys: [],
  rate_limit_per_min: 60,
  health_status: "ok",
  last_error: null,
  last_checked_at: null,
  ...over,
});

describe("connectorGroup", () => {
  it("data sources, news-only providers, market data", () => {
    expect(connectorGroup(c({ data_source: true, capabilities: ["notizie mondiali con tono"] }))).toBe("sources");
    expect(connectorGroup(c({ capabilities: ["news"] }))).toBe("news");
    expect(connectorGroup(c({ capabilities: ["bars", "news", "quote", "stream"] }))).toBe("market");
    expect(connectorGroup(c({ implemented: false, capabilities: [] }))).toBe("market");
  });
});

describe("connectorStatus", () => {
  it("picks the first thing the owner must know", () => {
    expect(connectorStatus(c({ implemented: false })).label).toBe("Disponibile prossimamente");
    expect(connectorStatus(c({ enabled: false, health_status: "error" })).label).toBe("Disattivato");
    expect(connectorStatus(c({ requires_key: true, secret_keys: ["api_key"], health_status: "error" }))).toEqual({
      tone: "setup", label: "Da configurare", reason: "chiave mancante",
    });
    expect(connectorStatus(c({ health_status: "error", last_error: "boom" }))).toEqual({ tone: "error", label: "Errore", reason: "boom" });
    expect(connectorStatus(c({ health_status: "error", last_error: "y".repeat(200) })).reason).toHaveLength(60);
    expect(connectorStatus(c({ health_status: "limited" })).label).toBe("Quota esaurita");
    expect(connectorStatus(c({ health_status: "ok" })).label).toBe("Operativo");
    expect(connectorStatus(c({ health_status: "unknown" })).label).toBe("Non verificato");
  });
});

describe("key row", () => {
  it("counts the stored secret fields", () => {
    expect(keyState(c({}))).toBe("none");
    expect(keyText(c({}))).toBe("Non serve");
    const etoro = { requires_key: true, config_fields: ["api_key", "user_key"], secret_keys: ["api_key", "user_key"] };
    expect(keyText(c({ ...etoro, config_masked: { api_key: "••••1" } }))).toBe("1 di 2 impostate");
    expect(keyText(c({ ...etoro, config_masked: { api_key: "••••1", user_key: "••••2" } }))).toBe("Impostate");
    expect(keyText(c({ ...etoro }))).toBe("Mancanti");
    expect(keyText(c({ config_fields: ["api_key"], secret_keys: ["api_key"] }))).toBe("Facoltativa, non impostata");
  });
});

describe("capabilitySummary", () => {
  it("reads the capabilities and asset classes in Italian", () => {
    expect(capabilitySummary(c({ capabilities: ["stream", "quote", "bars"], asset_classes: ["crypto", "us_equity"] }))).toBe(
      "Prezzi, storico e streaming di crypto e azioni USA",
    );
    expect(capabilitySummary(c({ capabilities: ["sentiment cripto"], asset_classes: [] }))).toBe("Sentiment cripto");
  });
});

describe("alpacaBudgetWarning", () => {
  const conn = (name: string, enabled: boolean, rate: number | null) =>
    ({ name, enabled, rate_limit_per_min: rate }) as unknown as Connector;

  it("warns when Alpaca's two connectors together exceed 200 requests a minute", () => {
    expect(alpacaBudgetWarning([conn("alpaca", true, null), conn("alpaca_options", true, null)])).toBe(
      "Alpaca conta 200 richieste al minuto per conto: alpaca (200) + alpaca_options (30) = 230",
    );
  });

  it("is silent while the options connector is off or within the account's budget", () => {
    expect(alpacaBudgetWarning([conn("alpaca", true, null), conn("alpaca_options", false, null)])).toBeNull();
    expect(alpacaBudgetWarning([conn("alpaca", true, 170), conn("alpaca_options", true, 30)])).toBeNull();
  });
});
