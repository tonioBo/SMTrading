import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import type { ConsensoReale, LabStrategy, RicercaCandidata } from "@/api/types";
import { commonHandlers } from "@/test/handlers";
import { renderApp } from "@/test/render";

vi.mock("@/lib/ws", async (orig) => ({
  ...(await orig<typeof import("@/lib/ws")>()),
  useLiveSocket: () => ({ socket: null, status: "open" }),
}));

const ATTESA: ConsensoReale = { stato: "attesa", si_possibile: true, motivo: null, chiesto_at: "2026-12-12T09:00:00Z", deciso_at: null, deciso_da: null, importo_eur: null };
const SI: ConsensoReale = { ...ATTESA, stato: "si", si_possibile: false, deciso_at: "2026-12-12T10:00:00Z", deciso_da: "m@example.com", importo_eur: "1500.00" };

const cand = (consenso: ConsensoReale | null) =>
  ({
    ref: "RIC-1", nome: "Rottura 20 giorni", descrizione: "d", stato: "proposta", motivo: null, strategia: "x", params: {}, simboli: ["AAPL"], valuta: "USD",
    genitore_ref: null, notte: "2026-12-14", metriche: {}, controlli: {}, dsr: 0.97, criteri: null, portafoglio: null, in_attesa_dal: "2026-12-15T05:00:00Z",
    in_prova_dal: "2026-12-15T05:00:00Z", proposta_at: null, approvata_at: null, reale_dal: null, chiusa_at: null, consenso,
  }) as RicercaCandidata;

const lab = (consenso: ConsensoReale | null) =>
  ({
    ref: "LAB-3", status: "new_reale", active: true, over_cap: false, since: null, description: "Segue la forza", universe: ["AAPL"], sets: [], macro_series: [],
    warmup_days: 0, stop_pct: null, sha256: "a", created_at: "2026-12-01T10:00:00Z", last_backtest_id: null, holdout_backtest_id: null, criteria: null,
    last_signals_day: null, nights_without_signals: 0, development: null, holdout: null, promoted_at: null, retired_at: null, reason: null, signals_day: null, signals: [], consenso,
  }) as LabStrategy;

let consenso: ConsensoReale | null = ATTESA;
let role = "admin";
let calls: { url: string; body: unknown }[] = [];
const server = setupServer(
  http.get("*/api/auth/me", () => HttpResponse.json({ email: "m@example.com", role, totp_enabled: true })),
  http.get("*/api/kill-switch", () => HttpResponse.json({ on: false })),
  http.get("*/api/ricerca", () =>
    HttpResponse.json({ notti: [], candidate: [], attesa: [], in_prova: [cand(consenso)], non_funziona: [], suggerite: [], soglie: {} }),
  ),
  http.get("*/api/lab", () =>
    HttpResponse.json({
      strategies: [lab(consenso)], slots_free: 5, recent_runs: [], nights: [], laboratorio: null, prove: { aperte: 0, capitale_eur: "0", totale_eur: "0", items: [] },
      consumption: { attempts_this_month: 0, runs_today: 0 }, cage: { up: true, queued_jobs: 0, last_night: null, last_error: null },
      guard: {
        threshold: 75, threshold_min: 30, threshold_max: 100, five_hour_threshold: 95, five_hour_threshold_min: 50, five_hour_threshold_max: 100, week_pct: 10,
        week_resets_at: null, five_hour_pct: null, five_hour_resets_at: null, fetched_at: null, data_age_min: 1, data_old: false, state: "attivo",
        since: null, reason: null, paused_for: null, checked_at: null, stale: false,
      },
    }),
  ),
  http.post("*/api/conti-reali/:ref/:what", async ({ request, params }) => {
    const text = await request.text();
    calls.push({ url: `${String(params.ref)}/${String(params.what)}`, body: text ? JSON.parse(text) : null });
    consenso = params.what === "si" ? SI : { ...ATTESA, stato: "no" };
    return HttpResponse.json(consenso);
  }),
  ...commonHandlers,
);
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
beforeEach(() => {
  consenso = ATTESA;
  role = "admin";
  calls = [];
});
afterEach(() => server.resetHandlers());
afterAll(() => server.close());

const AMOUNT = "Importo massimo per questa strategia sui conti reali (€)";

describe.each([
  ["/ricerca-notturna", "RIC-1"],
  ["/sperimentatore", "LAB-3"],
])("ContiReali on %s", (path, ref) => {
  it("asks for the amount and the TOTP, then shows it admitted", async () => {
    renderApp(path);
    const box = await screen.findByRole("group", { name: `Conti reali ${ref}` });
    expect(within(box).getByText("pronta · aspetta il tuo sì")).toBeInTheDocument();
    await userEvent.click(within(box).getByRole("button", { name: "Ammetti sui conti reali" }));
    const dialog = await screen.findByRole("dialog");
    const ok = within(dialog).getByRole("button", { name: "Ammetti sui conti reali" });
    expect(within(dialog).getByLabelText(AMOUNT)).toHaveValue("");
    await userEvent.type(within(dialog).getByLabelText("Codice TOTP"), "123456");
    expect(ok).toBeDisabled(); // no amount, no yes
    await userEvent.type(within(dialog).getByLabelText(AMOUNT), "1.500");
    expect(ok).toBeDisabled(); // ambiguous
    await userEvent.clear(within(dialog).getByLabelText(AMOUNT));
    await userEvent.type(within(dialog).getByLabelText(AMOUNT), "0");
    expect(ok).toBeDisabled();
    await userEvent.clear(within(dialog).getByLabelText(AMOUNT));
    await userEvent.type(within(dialog).getByLabelText(AMOUNT), "1500");
    await userEvent.click(ok);
    expect(await screen.findByText(/sui conti reali fino a .*1\.500,00/)).toBeInTheDocument();
    expect(calls).toEqual([{ url: `${ref}/si`, body: { totp: "123456", importo_eur: "1500" } }]);
  });
});

describe("ContiReali", () => {
  it("revokes without a code and changes the amount with one", async () => {
    consenso = SI;
    renderApp("/ricerca-notturna");
    const box = await screen.findByRole("group", { name: "Conti reali RIC-1" });
    await userEvent.click(within(box).getByRole("button", { name: "Cambia importo" }));
    const change = await screen.findByRole("dialog");
    expect(within(change).getByLabelText(AMOUNT)).toHaveValue("");
    expect(within(change).getByLabelText("Codice TOTP")).toBeInTheDocument();
    await userEvent.click(within(change).getByRole("button", { name: "Annulla" }));
    await userEvent.click(within(box).getByRole("button", { name: "Revoca" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).queryByLabelText("Codice TOTP")).toBeNull();
    await userEvent.click(within(dialog).getByRole("button", { name: "Revoca" }));
    expect(await screen.findByText(/hai detto no/)).toBeInTheDocument();
    expect(calls).toEqual([{ url: "RIC-1/no", body: null }]);
  });

  it("shows no button to a viewer, nothing before the request, and why it is no longer ready", async () => {
    role = "viewer";
    consenso = { ...ATTESA, si_possibile: false, motivo: "i criteri del secondo periodo non sono più rispettati" };
    const { unmount } = renderApp("/ricerca-notturna");
    const box = await screen.findByRole("group", { name: "Conti reali RIC-1" });
    expect(within(box).getByText(/criteri del secondo periodo/)).toBeInTheDocument();
    expect(within(box).queryByRole("button")).toBeNull();
    unmount();
    consenso = null;
    renderApp("/ricerca-notturna");
    expect(await screen.findByText(/Sui conti reali serve il tuo sì/)).toBeInTheDocument();
    expect(await screen.findByText("Rottura 20 giorni")).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: /Conti reali/ })).toBeNull();
  });
});
