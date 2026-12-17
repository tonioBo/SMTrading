import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { reorder } from "@/lib/reorder";
import { renderApp } from "@/test/render";
import { commonHandlers } from "@/test/handlers";

vi.mock("@/lib/ws", async (orig) => ({
  ...(await orig<typeof import("@/lib/ws")>()),
  useLiveSocket: () => ({ socket: null, status: "open" }),
}));

const connector = (over: Record<string, unknown>) => ({
  name: "twelvedata",
  enabled: true,
  requires_key: true,
  capabilities: ["quote", "bars"],
  asset_classes: ["forex"],
  implemented: true,
  config_masked: { api_key: "••••abcd", ws_url: "wss://example.test" },
  config_fields: [],
  secret_keys: ["api_key"],
  rate_limit_per_min: 60,
  health_status: "ok",
  last_error: null,
  last_checked_at: null,
  ...over,
});

let patches: { name: string; body: Record<string, unknown> }[] = [];
let puts: unknown[] = [];
const server = setupServer(
  ...commonHandlers,
  http.get("*/api/auth/me", () => HttpResponse.json({ email: "admin@example.com", totp_enabled: false })),
  http.get("*/api/kill-switch", () => HttpResponse.json({ on: false })),
  http.get("*/api/connectors", () =>
    HttpResponse.json([
      connector({}),
      connector({ name: "revolutx", implemented: false, enabled: false, config_masked: {}, secret_keys: [] }),
      connector({
        name: "etoro",
        enabled: false,
        capabilities: ["bars", "quote"],
        asset_classes: ["crypto", "us_equity"],
        config_masked: { api_key: "••••0001" },
        config_fields: ["api_key", "user_key"],
        secret_keys: ["api_key", "user_key"],
      }),
      connector({
        name: "rssnews",
        requires_key: false,
        capabilities: ["news"],
        asset_classes: ["crypto"],
        config_masked: {},
        secret_keys: [],
      }),
      connector({
        name: "fred",
        requires_key: false,
        capabilities: ["dati economici USA"],
        asset_classes: [],
        config_masked: {},
        secret_keys: [],
        data_source: true,
        description: "Dati economici USA della Fed di St. Louis",
        health_status: "unknown",
      }),
      connector({
        name: "alpaca",
        enabled: false,
        capabilities: ["bars", "news", "quote", "stream"],
        asset_classes: ["crypto", "us_equity"],
        config_masked: {},
        config_fields: ["key_id", "secret_key"],
        secret_keys: ["key_id", "secret_key"],
      }),
    ]),
  ),
  http.patch("*/api/connectors/:name", async ({ request, params }) => {
    const body = (await request.json()) as Record<string, unknown>;
    patches.push({ name: String(params.name), body });
    return HttpResponse.json(connector({ name: params.name, rate_limit_per_min: body.rate_limit_per_min ?? 60 }));
  }),
  http.post("*/api/connectors/:name/test", ({ params }) =>
    params.name === "alpaca"
      ? HttpResponse.json(
          { code: "INVALID_ORDER", message: "configurazione incompleta: inserisci Key ID e Secret Key", details: { field: "config" } },
          { status: 400 },
        )
      : HttpResponse.json({ ok: false, error: "timeout", checked_at: "2026-11-13T10:00:00Z" }),
  ),
  http.get("*/api/provider-priorities", () =>
    HttpResponse.json([
      { asset_class: "us_equity", capability: "quote", providers: ["alpaca", "finnhub", "yahoo"] },
      { asset_class: "us_equity", capability: "fx", providers: [] },
    ]),
  ),
  http.put("*/api/provider-priorities", async ({ request }) => {
    const body = await request.json();
    puts.push(body);
    return HttpResponse.json(body);
  }),
  http.get("*/api/marketdata/stream-status", () =>
    HttpResponse.json({
      streams: {
        "kraken:crypto": { symbols: ["BTC-USD"], state: "backoff" },
        "alpaca:us_equity": {
          symbols: ["SPY"], state: "backoff",
          note: "Rifiutato dal provider (connection limit exceeded): prezzi in polling, nuovo tentativo tra 180 s",
        },
      },
      polling: ["AAPL"],
      available: true,
      tracked: ["BTC-USD", "AAPL"],
    }),
  ),
);
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => {
  server.resetHandlers();
  patches = [];
  puts = [];
});
afterAll(() => server.close());

describe("reorder", () => {
  it("moves an item and never mutates the input", () => {
    const list = ["a", "b", "c"];
    expect(reorder(list, 0, 2)).toEqual(["b", "c", "a"]);
    expect(reorder(list, 2, 0)).toEqual(["c", "a", "b"]);
    expect(list).toEqual(["a", "b", "c"]);
  });
  it("ignores out-of-range or no-op moves", () => {
    expect(reorder(["a", "b"], 0, 5)).toEqual(["a", "b"]);
    expect(reorder(["a", "b"], 1, 1)).toEqual(["a", "b"]);
  });
});

const QUOTA = {
  per_min: 8, per_hour: null, per_day: 800, used_minute: 2, used_hour: 40, used_day: 760,
  pct_minute: 25, pct_hour: null, pct_day: 95, demoted: true, demoted_reason: "429", demoted_until: "2026-11-21T00:00:00Z",
  resets_at: "2026-11-21T00:00:00Z", defaults: { per_min: 8, per_hour: null, per_day: 800 }, custom: [],
  note: "da verificare: i valori predefiniti sono quelli dei piani gratuiti pubblicati",
};

describe("Connectors quotas", () => {
  it("shows the usage bars, edits the budgets and lifts a 429 demotion", async () => {
    server.use(
      http.get("*/api/connectors", () => HttpResponse.json([connector({ quota: QUOTA })])),
      http.patch("*/api/connectors/:name", async ({ request }) => {
        patches.push({ name: "twelvedata", body: (await request.json()) as Record<string, unknown> });
        return HttpResponse.json(connector({ quota: QUOTA }));
      }),
    );
    const user = userEvent.setup();
    renderApp("/connettori");
    const card = await screen.findByLabelText("Connettore twelvedata");
    expect(within(card).queryByRole("progressbar")).not.toBeInTheDocument();
    expect(within(card).getByText("Quota esaurita")).toBeInTheDocument();
    await user.click(within(card).getByRole("button", { name: "Avanzate" }));
    expect(within(card).getByRole("progressbar", { name: "Al giorno (UTC) twelvedata" })).toHaveAttribute("aria-valuenow", "95");
    expect(within(card).getByRole("progressbar", { name: "Al minuto twelvedata" })).toHaveAttribute("aria-valuenow", "25");
    expect(within(card).queryByRole("progressbar", { name: "All'ora twelvedata" })).not.toBeInTheDocument();
    expect(within(card).getByText(/ha risposto 429/)).toBeInTheDocument();
    expect(within(card).getByLabelText("Quota giornaliera")).toHaveAttribute("placeholder", "predefinita 800");
    expect(within(card).getByText(/da verificare/)).toBeInTheDocument();

    await user.type(within(card).getByLabelText("Quota giornaliera"), "5000");
    await user.type(within(card).getByLabelText("Quota oraria"), "0");
    await user.click(within(card).getByRole("button", { name: "Salva" }));
    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0].body).toEqual({ hourly_budget: 0, daily_budget: 5000 });

    await user.click(within(card).getByRole("button", { name: "Riattiva subito" }));
    await waitFor(() => expect(patches).toHaveLength(2));
    expect(patches[1].body).toEqual({ clear_quota_block: true });
  });

  it("an emptied custom budget goes back to the default; a bad one is refused", async () => {
    server.use(http.get("*/api/connectors", () =>
      HttpResponse.json([connector({ quota: { ...QUOTA, per_day: 300, custom: ["per_day"], demoted: false, demoted_reason: null } })])));
    const user = userEvent.setup();
    renderApp("/connettori");
    const card = await screen.findByLabelText("Connettore twelvedata");
    await user.click(within(card).getByRole("button", { name: "Avanzate" }));
    const daily = within(card).getByLabelText("Quota giornaliera");
    expect(daily).toHaveValue("300");
    await user.clear(daily);
    await user.type(daily, "x");
    await user.click(within(card).getByRole("button", { name: "Salva" }));
    expect(await within(card).findByRole("alert")).toHaveTextContent("Quota non valida");
    await user.clear(daily);
    await user.click(within(card).getByRole("button", { name: "Salva" }));
    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0].body).toEqual({ daily_budget: null });
  });
});

describe("Connectors", () => {
  const group = (title: string) => screen.getByRole("region", { name: title });

  it("groups the connectors from what the server says they are", async () => {
    renderApp("/connettori");
    await screen.findByLabelText("Connettore twelvedata");
    const cards = (title: string) =>
      Array.from(group(title).querySelectorAll("[aria-label^='Connettore ']")).map((el) => el.getAttribute("aria-label"));
    // implemented first, then active, then by name
    expect(cards("Prezzi di mercato")).toEqual(["Connettore twelvedata", "Connettore alpaca", "Connettore etoro", "Connettore revolutx"]);
    expect(cards("Notizie")).toEqual(["Connettore rssnews"]);
    expect(cards("Fonti dati per gli agenti")).toEqual(["Connettore fred"]);
    expect(within(group("Fonti dati per gli agenti")).getByText(/sola lettura/)).toBeInTheDocument();
    expect(within(group("Prezzi di mercato")).getByText(/attivi su/)).toHaveTextContent("1 attivi su 4");
  });

  it("lays the cards out in an equal-height grid with the advanced settings collapsed", async () => {
    renderApp("/connettori");
    const card = await screen.findByLabelText("Connettore twelvedata");
    expect(card).toHaveClass("h-full", "flex", "flex-col");
    expect(card.parentElement).toHaveClass("h-full");
    expect(screen.getByTestId("gruppo-market")).toHaveClass("grid", "items-stretch");
    const advanced = within(card).getByRole("button", { name: "Avanzate" });
    expect(advanced).toHaveAttribute("aria-expanded", "false");
    expect(within(card).queryByLabelText("Limite richieste al minuto")).not.toBeInTheDocument();
    expect(within(card).queryByRole("button", { name: "Salva" })).not.toBeInTheDocument();
  });

  it("maps the state to one pill", async () => {
    server.use(
      http.get("*/api/connectors", () =>
        HttpResponse.json([
          connector({ name: "finnhub", health_status: "error", last_error: "HTTP 401 Unauthorized ".repeat(6) }),
          connector({ name: "alpaca", config_masked: {}, config_fields: ["key_id", "secret_key"], secret_keys: ["key_id", "secret_key"] }),
          connector({ name: "binance", enabled: false }),
          connector({ name: "kraken", health_status: "unknown" }),
          connector({ name: "yahoo" }),
        ]),
      ),
    );
    renderApp("/connettori");
    const pill = async (name: string) => within(await screen.findByLabelText(`Connettore ${name}`)).getByText((_, el) => el?.hasAttribute("data-tone") ?? false);
    expect(await pill("finnhub")).toHaveTextContent(/^Errore\(HTTP 401 Unauthorized.*…\)$/);
    expect(await pill("alpaca")).toHaveTextContent("Da configurare(chiave mancante)");
    expect(await pill("binance")).toHaveTextContent("Disattivato");
    expect(await pill("kraken")).toHaveTextContent("Non verificato");
    expect(await pill("yahoo")).toHaveTextContent("Operativo");
    expect(screen.getByLabelText("Connettore finnhub")).toHaveAttribute("data-status", "error");
  });

  it("does not send an untouched masked key, and sends a typed one", async () => {
    const user = userEvent.setup();
    renderApp("/connettori");
    const card = await screen.findByLabelText("Connettore twelvedata");
    expect(within(card).getByLabelText("Chiave")).toHaveTextContent("Chiave: Impostata");
    expect(within(card).queryByLabelText("Chiave API")).not.toBeInTheDocument();
    await user.click(within(card).getByRole("button", { name: "Avanzate" }));
    expect(within(card).getByLabelText("Indirizzo WebSocket")).toHaveValue("wss://example.test");
    const rate = within(card).getByLabelText("Limite richieste al minuto");
    await user.clear(rate);
    await user.type(rate, "30");
    await user.click(within(card).getByRole("button", { name: "Salva" }));
    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0].body).toEqual({ rate_limit_per_min: 30 });

    await user.click(within(card).getByRole("button", { name: "Cambia la chiave di twelvedata" }));
    expect(within(card).getByLabelText("Chiave API")).toHaveAttribute("placeholder", "••••abcd");
    await user.type(within(card).getByLabelText("Chiave API"), "NEWSECRET");
    await user.click(within(card).getByRole("button", { name: "Salva" }));
    await waitFor(() => expect(patches).toHaveLength(2));
    expect(patches[1].body).toEqual({ config: { api_key: "NEWSECRET", ws_url: "wss://example.test" } });
  });

  it("keyless crypto news connector shows its description and no key action", async () => {
    renderApp("/connettori");
    const card = await screen.findByLabelText("Connettore rssnews");
    expect(within(card).getByText("Notizie crypto (CoinDesk, Cointelegraph)")).toBeInTheDocument();
    expect(within(card).queryByLabelText("Chiave")).not.toBeInTheDocument(); // no key needed: no row
    expect(within(card).queryByRole("button", { name: /chiave di rssnews/ })).not.toBeInTheDocument();
    const other = await screen.findByLabelText("Connettore twelvedata");
    expect(within(other).queryByText(/Notizie crypto/)).not.toBeInTheDocument();
    expect(within(other).getByText("Prezzi e storico di forex")).toBeInTheDocument();
  });

  it("a free data source shows its own description, capabilities and an optional key", async () => {
    server.use(
      http.get("*/api/connectors", () =>
        HttpResponse.json([
          connector({
            name: "fred",
            requires_key: false,
            capabilities: ["dati economici USA"],
            asset_classes: [],
            config_masked: {},
            config_fields: ["api_key"],
            secret_keys: ["api_key"],
            data_source: true,
            description: "Dati economici USA della Fed di St. Louis",
            health_status: "unknown",
          }),
        ]),
      ),
    );
    const user = userEvent.setup();
    renderApp("/connettori");
    const card = await screen.findByLabelText("Connettore fred");
    expect(within(card).getByText("Dati economici USA della Fed di St. Louis")).toBeInTheDocument();
    expect(within(card).getByText("Dati economici USA")).toBeInTheDocument();
    expect(within(card).getByLabelText("Chiave")).toHaveTextContent("Facoltativa, non impostata");
    expect(within(card).getByText("Non verificato")).toBeInTheDocument();
    await user.click(within(card).getByRole("button", { name: "Inserisci la chiave di fred" }));
    await user.type(within(card).getByLabelText("Chiave API (gratuita, da fred.stlouisfed.org)"), "FREDKEY");
    await user.click(within(card).getByRole("button", { name: "Salva" }));
    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0]).toEqual({ name: "fred", body: { config: { api_key: "FREDKEY" } } });
  });

  it("sends null to remove a key", async () => {
    const user = userEvent.setup();
    renderApp("/connettori");
    const card = await screen.findByLabelText("Connettore twelvedata");
    await user.click(within(card).getByRole("button", { name: "Cambia la chiave di twelvedata" }));
    await user.click(within(card).getByRole("button", { name: "Rimuovi Chiave API" }));
    await user.click(within(card).getByRole("button", { name: "Salva" }));
    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0].body).toEqual({ config: { api_key: null, ws_url: "wss://example.test" } });
  });

  it("etoro connector shows api and user key fields masked with guide", async () => {
    const user = userEvent.setup();
    renderApp("/connettori");
    const card = await screen.findByLabelText("Connettore etoro");
    expect(within(card).getByLabelText("Chiave")).toHaveTextContent("1 di 2 impostate");
    await user.click(within(card).getByRole("button", { name: "Cambia la chiave di etoro" }));
    const apiKey = within(card).getByLabelText("Chiave API (x-api-key)");
    const userKey = within(card).getByLabelText("Chiave utente (x-user-key)");
    expect(apiKey).toHaveAttribute("type", "password");
    expect(apiKey).toHaveAttribute("placeholder", "••••0001");
    expect(apiKey).toHaveValue("");
    expect(userKey).toHaveAttribute("type", "password");
    expect(userKey).toHaveValue("");
    expect(within(card).getByText(/chiave dedicata, ambiente Demo, permesso Read/)).toBeInTheDocument();
    expect(within(card).getByText(/non riusare le chiavi dei collegamenti/)).toBeInTheDocument();
    expect(within(card).getByRole("link", { name: /autenticazione eToro/ })).toHaveAttribute(
      "href",
      "https://api-portal.etoro.com/core/getting-started/authentication.md",
    );
    await user.click(within(card).getByRole("button", { name: "Avanzate" }));
    expect(within(card).getByLabelText("Limite richieste al minuto")).toHaveValue("60");

    // the missing user key is sent; the untouched masked api key is kept by the server
    await user.type(userKey, "USERKEY123");
    await user.click(within(card).getByRole("button", { name: "Salva" }));
    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0]).toEqual({ name: "etoro", body: { config: { user_key: "USERKEY123" } } });
  });

  it("alpaca connector shows Key ID and Secret Key (no api_key) and names missing keys on test", async () => {
    const user = userEvent.setup();
    renderApp("/connettori");
    const card = await screen.findByLabelText("Connettore alpaca");
    expect(within(card).getByLabelText("Chiave")).toHaveTextContent("Mancanti");
    await user.click(within(card).getByRole("button", { name: "Inserisci la chiave di alpaca" }));
    const keyId = within(card).getByLabelText("Key ID");
    const secret = within(card).getByLabelText("Secret Key");
    expect(keyId).toHaveAttribute("type", "password");
    expect(secret).toHaveAttribute("type", "password");
    expect(within(card).queryByLabelText("Chiave API")).not.toBeInTheDocument();
    expect(within(card).getByText("Le stesse chiavi del conto Alpaca (Paper va bene).")).toBeInTheDocument();

    await user.click(within(card).getByRole("button", { name: "Prova alpaca" }));
    expect(await within(card).findByText(/configurazione incompleta: inserisci Key ID e Secret Key/)).toBeInTheDocument();

    await user.type(keyId, "PKTEST1");
    await user.type(secret, "SECRET1");
    await user.click(within(card).getByRole("button", { name: "Salva" }));
    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0]).toEqual({ name: "alpaca", body: { config: { key_id: "PKTEST1", secret_key: "SECRET1" } } });
  });

  it("alpaca's optional historical feed lives in the advanced settings", async () => {
    server.use(
      http.get("*/api/connectors", () =>
        HttpResponse.json([
          connector({
            name: "alpaca",
            config_masked: { key_id: "••••k1", secret_key: "••••s1" },
            config_fields: ["key_id", "secret_key", "historical_feed"],
            secret_keys: ["key_id", "secret_key"],
          }),
        ]),
      ),
    );
    const user = userEvent.setup();
    renderApp("/connettori");
    const card = await screen.findByLabelText("Connettore alpaca");
    expect(within(card).getByLabelText("Chiave")).toHaveTextContent("Impostate");
    await user.click(within(card).getByRole("button", { name: "Cambia la chiave di alpaca" }));
    expect(within(card).queryByLabelText(/Feed dello storico/)).not.toBeInTheDocument();
    await user.click(within(card).getByRole("button", { name: "Avanzate" }));
    await user.type(within(card).getByLabelText(/Feed dello storico/), "sip");
    await user.click(within(card).getByRole("button", { name: "Salva" }));
    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0].body).toEqual({ config: { historical_feed: "sip" } });
  });

  it("a required non-secret field (Bluesky's handle) is in the key panel with the password, not in the advanced settings", async () => {
    server.use(
      http.get("*/api/connectors", () =>
        HttpResponse.json([
          connector({
            name: "social_bluesky",
            data_source: true,
            enabled: false,
            config_masked: {},
            config_fields: ["handle", "app_password", "pds_url"],
            required_fields: ["handle", "app_password"],
            secret_keys: ["app_password"],
            health_status: "unknown",
          }),
        ]),
      ),
    );
    const user = userEvent.setup();
    renderApp("/connettori");
    const card = await screen.findByLabelText("Connettore social_bluesky");
    expect(within(card).getByLabelText("Chiave")).toHaveTextContent("Mancanti");
    await user.click(within(card).getByRole("button", { name: "Inserisci la chiave di social_bluesky" }));
    const handle = within(card).getByLabelText(/Handle/);
    expect(handle).toHaveAttribute("type", "text");
    expect(within(card).getByLabelText(/App password/)).toHaveAttribute("type", "password");
    expect(within(card).queryByLabelText(/Server PDS/)).not.toBeInTheDocument();
    await user.click(within(card).getByRole("button", { name: "Avanzate" }));
    const advanced = within(card).getByLabelText("Avanzate social_bluesky");
    expect(within(advanced).getByLabelText(/Server PDS/)).toBeInTheDocument();
    expect(within(advanced).queryByLabelText(/Handle/)).not.toBeInTheDocument();
    expect(within(card).getAllByLabelText(/Handle/)).toHaveLength(1);

    await user.type(handle, "me.bsky.social");
    await user.type(within(card).getByLabelText(/App password/), "abcd-efgh-ijkl-mnop");
    await user.click(within(card).getByRole("button", { name: "Salva" }));
    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0]).toEqual({
      name: "social_bluesky",
      body: { config: { handle: "me.bsky.social", app_password: "abcd-efgh-ijkl-mnop" } },
    });
  });

  it("SMMesh (the GPU's bus): the project's key masked in the key panel, the node's address and name in the advanced settings", async () => {
    server.use(
      http.get("*/api/connectors", () =>
        HttpResponse.json([
          connector({
            name: "smmesh",
            data_source: true,
            enabled: false,
            config_masked: {},
            config_fields: ["project_key", "base_url", "node_name"],
            required_fields: ["project_key"],
            secret_keys: ["project_key"],
            health_status: "unknown",
          }),
        ]),
      ),
    );
    const user = userEvent.setup();
    renderApp("/connettori");
    const card = await screen.findByLabelText("Connettore smmesh");
    expect(within(card).getByLabelText("Chiave")).toHaveTextContent("Mancante");
    await user.click(within(card).getByRole("button", { name: "Inserisci la chiave di smmesh" }));
    const key = within(card).getByLabelText(/Chiave del progetto/);
    expect(key).toHaveAttribute("type", "password");
    await user.click(within(card).getByRole("button", { name: "Avanzate" }));
    const advanced = within(card).getByLabelText("Avanzate smmesh");
    expect(within(advanced).getByLabelText(/Indirizzi dei nodi di partenza/)).toBeInTheDocument();
    expect(within(advanced).getByLabelText(/Nome del nodo/)).toBeInTheDocument();
    await user.type(key, "smk-progetto-123");
    await user.click(within(card).getByRole("button", { name: "Salva" }));
    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0]).toEqual({ name: "smmesh", body: { config: { project_key: "smk-progetto-123" } } });
  });

  it("marks unimplemented connectors and disables the switch", async () => {
    renderApp("/connettori");
    const card = await screen.findByLabelText("Connettore revolutx");
    expect(within(card).getByText("Disponibile prossimamente")).toBeInTheDocument();
    expect(within(card).getByRole("switch", { name: "Attiva revolutx" })).toBeDisabled();
    expect(within(card).queryByRole("button", { name: /Prova/ })).not.toBeInTheDocument();
  });

  it("shows the connection test outcome", async () => {
    const user = userEvent.setup();
    renderApp("/connettori");
    const card = await screen.findByLabelText("Connettore twelvedata");
    await user.click(within(card).getByRole("button", { name: "Prova twelvedata" }));
    expect(await within(card).findByText("Prova non riuscita: timeout")).toBeInTheDocument();
  });

  it("reorders a priority list and PUTs that cell", async () => {
    const user = userEvent.setup();
    renderApp("/connettori");
    await user.click(await screen.findByRole("button", { name: "Sposta giù alpaca" }));
    const list = screen.getByRole("list", { name: "Priorità us_equity quote" });
    expect(within(list).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["finnhub", "alpaca", "yahoo"]);
    await user.click(screen.getByRole("button", { name: "Salva priorità us_equity quote" }));
    await waitFor(() => expect(puts).toHaveLength(1));
    expect(puts[0]).toEqual({ asset_class: "us_equity", capability: "quote", providers: ["finnhub", "alpaca", "yahoo"] });
    expect(screen.queryByText("fx")).not.toBeInTheDocument();
  });

  it("shows stream state and polling symbols", async () => {
    renderApp("/connettori");
    expect(await screen.findByText("kraken:crypto")).toBeInTheDocument();
    expect(screen.getAllByText("In attesa di riconnessione")).toHaveLength(2);
    expect(screen.getByText(/connection limit exceeded.*polling/)).toBeInTheDocument();
    expect(screen.getByText("In polling: AAPL")).toBeInTheDocument();
  });
});

describe("Connectors · revisione 15/12 (2·I1): switching off a price source asks first", () => {
  it("lists where the connector is in the price priorities and patches only after the confirmation", async () => {
    server.use(
      http.get("*/api/provider-priorities", () =>
        HttpResponse.json([
          { asset_class: "us_equity", capability: "quote", providers: ["alpaca", "twelvedata"] },
          { asset_class: "forex", capability: "bars", providers: ["twelvedata"] },
        ]),
      ),
    );
    const user = userEvent.setup();
    renderApp("/connettori");
    const card = await screen.findByLabelText("Connettore twelvedata");
    await user.click(within(card).getByRole("switch", { name: "Attiva twelvedata" }));
    const dialog = await screen.findByRole("dialog", { name: "Spegnere twelvedata?" });
    expect(patches).toEqual([]);
    expect(dialog).toHaveTextContent("Azioni USA · quote (2° di 2)");
    expect(dialog).toHaveTextContent("Forex · bars (1° di 1, l'unico)");
    expect(dialog).toHaveTextContent(/stop dei conti reali/);
    await user.click(within(dialog).getByRole("button", { name: "Annulla" }));
    expect(patches).toEqual([]);
    await user.click(within(card).getByRole("switch", { name: "Attiva twelvedata" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Spegni" }));
    await waitFor(() => expect(patches).toEqual([{ name: "twelvedata", body: { enabled: false } }]));
  });

  it("switches a connector on at once", async () => {
    const user = userEvent.setup();
    renderApp("/connettori");
    const card = await screen.findByLabelText("Connettore etoro");
    await user.click(within(card).getByRole("switch", { name: "Attiva etoro" }));
    await waitFor(() => expect(patches).toEqual([{ name: "etoro", body: { enabled: true } }]));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});

