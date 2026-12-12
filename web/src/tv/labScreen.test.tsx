import { render, screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it } from "vitest";
import type { TvLabData, TvLabStrategy } from "@/api/tvTypes";
import { GROUP_SHOWN, LabScreen, nextNightText, RUNS_SHOWN } from "@/tv/labScreen";

const NOW = "2026-12-08T14:00:00Z";

const strategy = (over: Partial<TvLabStrategy> = {}): TvLabStrategy => ({
  ref: "LAB-7",
  status: "in_prova",
  description: "Compra dopo tre giorni di rialzo",
  over_cap: false,
  criteria: null,
  development: { status: "completed", metrics: { total_return_pct: "4.2", max_drawdown_pct: "3.1", trades: 12 }, reason: null },
  holdout: null,
  nights_without_signals: 0,
  reason: null,
  ...over,
});

const criteria = {
  trading_days: 12,
  closed_trades: 6,
  net_pnl_eur: "84",
  max_drawdown_pct: "3",
  live_mean_per_trade: null,
  holdout_mean_per_trade: null,
  live_vs_holdout: null,
  met: { giorni: false, operazioni: false, netto: true, drawdown: true, vivo_vs_storico: false },
  all_met: false,
  stale: false,
  reale_ready: false,
  nights_without_signals: 0,
};

const lab = (over: Partial<TvLabData> = {}): TvLabData => ({
  screen: "lab",
  now: NOW,
  groups: [
    { key: "in_prova", count: 2, more: 0, items: [strategy(), strategy({ ref: "LAB-8", description: "Una prova che guarda il futuro", development: { status: "failed", metrics: null, reason: "ZeroDivisionError: division by zero" } })] },
    { key: "attive", count: 1, more: 0, items: [strategy({ ref: "LAB-3", status: "sperimentale", criteria, nights_without_signals: 2 })] },
    { key: "scartate", count: 9, more: 3, items: [strategy({ ref: "LAB-2", status: "ritirata", reason: "due notti senza segnali" })] },
  ],
  runs: [
    { id: "r2", ref: "LAB-8", kind: "sviluppo", status: "failed", at: "2026-12-08T13:00:00Z", metrics: null, reason: "ZeroDivisionError: division by zero", lookahead: "errore" },
    { id: "r1", ref: "LAB-7", kind: "holdout", status: "completed", at: "2026-12-08T12:00:00Z", metrics: { total_return_pct: "4.2", max_drawdown_pct: "3.1", trades: 12 }, reason: null, lookahead: null },
  ],
  night: {
    day: "2026-12-07",
    counts: { ok: 2, errore: 1, gabbia_ferma: 0 },
    items: [
      { ref: "LAB-3", status: "ok", message: null },
      { ref: "LAB-4", status: "ok", message: null },
      { ref: "LAB-5", status: "errore", message: "KeyError: 'AAPL'" },
    ],
  },
  next_night: "2026-12-08T21:40:00Z",
  night_running: false,
  cage: { status: "ok", summary: "Segnali di 3 strategie calcolati nella notte del 07/12", up: true, queued_jobs: 0 },
  slots_free: 4,
  slots: 5,
  laboratorio: { name: "Laboratorio", code: "LAB", equity_eur: "20150.40", positions: 2 },
  prove: {
    aperte: 2,
    capitale_eur: "8000",
    totale_eur: "8075.25",
    items: [
      { ref: "LAB-2", equity_eur: "4100.00", finita_at: null, motivo: null, linea: [{ day: "2026-12-07", equity_eur: "4000" }, { day: "2026-12-08", equity_eur: "4100" }] },
      { ref: "LAB-5", equity_eur: "3975.25", finita_at: null, motivo: null, linea: [] },
    ],
  },
  guard: { threshold: 70, week_pct: 41.6, state: "attiva", since: null, stale: false, data_old: false },
  notes: [],
  ...over,
});

let body: TvLabData | null = null;
const server = setupServer(http.get("*/api/tv-display/lab", () => HttpResponse.json(body)));
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());

describe("«Sperimentatore» on the TV", () => {
  it("the strategies by state, with their key numbers", async () => {
    body = lab();
    render(<LabScreen />);
    const inTrial = await screen.findByRole("region", { name: "In prova" });
    expect(within(inTrial).getByText("LAB-7")).toBeInTheDocument();
    expect(within(inTrial).getByText("Compra dopo tre giorni di rialzo")).toBeInTheDocument();
    expect(within(inTrial).getByText(/rendimento \+4,2% · perdita massima 3,1% · 12 operazioni/)).toBeInTheDocument();
    expect(within(inTrial).getByText("ZeroDivisionError: division by zero")).toBeInTheDocument();
    expect(within(inTrial).getByText("2")).toBeInTheDocument(); // the count in the title

    const active = screen.getByRole("region", { name: "Attive" });
    expect(within(active).getByText("LAB-3")).toBeInTheDocument();
    expect(within(active).getByText("sperimentale")).toBeInTheDocument();
    expect(within(active).getByText("12/20 giorni")).toBeInTheDocument();
    expect(within(active).getByText("6/10 operazioni")).toBeInTheDocument();
    expect(within(active).getByText(/2 notti di fila senza segnali/)).toBeInTheDocument();

    const dropped = screen.getByRole("region", { name: "Scartate" });
    expect(within(dropped).getByText("ritirata")).toBeInTheDocument();
    expect(within(dropped).getByText("due notti senza segnali")).toBeInTheDocument();
    expect(within(dropped).getByText("e altre 8")).toBeInTheDocument();
  });

  it("each group shows what fits the screen, the rest as «e altre N»", async () => {
    const five = Array.from({ length: 5 }, (_, i) => strategy({ ref: `LAB-${10 + i}` }));
    body = lab({ groups: [{ key: "in_prova", count: 5, more: 0, items: five }, ...lab().groups.slice(1)] });
    render(<LabScreen />);
    const inTrial = await screen.findByRole("region", { name: "In prova" });
    expect(within(inTrial).getAllByRole("listitem")).toHaveLength(GROUP_SHOWN.in_prova);
    expect(within(inTrial).getByText(`e altre ${5 - GROUP_SHOWN.in_prova}`)).toBeInTheDocument();
  });

  it("the latest trials as compact rows, a failure in one line", async () => {
    body = lab();
    render(<LabScreen />);
    const runs = await screen.findByRole("list", { name: "Ultime prove" });
    const rows = within(runs).getAllByRole("listitem");
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent("LAB-8");
    expect(rows[0]).toHaveTextContent("respinta");
    expect(rows[0]).toHaveTextContent("errore del codice");
    expect(rows[0]).toHaveTextContent("ZeroDivisionError: division by zero");
    expect(rows[1]).toHaveTextContent("prova finale");
    expect(rows[1]).toHaveTextContent("completata");
    expect(rows[1]).toHaveTextContent("rendimento +4,2%");
  });

  it("at most RUNS_SHOWN trials", async () => {
    const many = Array.from({ length: 12 }, (_, i) => ({ ...lab().runs[1], id: `r${i}`, ref: `LAB-${i}` }));
    body = lab({ runs: many });
    render(<LabScreen />);
    const runs = await screen.findByRole("list", { name: "Ultime prove" });
    expect(within(runs).getAllByRole("listitem")).toHaveLength(RUNS_SHOWN);
  });

  it("last night, the next one, the cage and the Laboratorio", async () => {
    body = lab();
    render(<LabScreen />);
    const status = await screen.findByRole("status", { name: "Stato del Laboratorio" });
    expect(status).toHaveTextContent("Gabbia attiva");
    expect(status).toHaveTextContent("Segnali di 3 strategie calcolati nella notte del 07/12");
    expect(status).toHaveTextContent("posti liberi 4 di 5");
    expect(status).toHaveTextContent(/20\.150,40/);
    expect(status).toHaveTextContent(/2 prove nei portafogli nascosti 8\.075,25 €? su 8\.000,00/);
    expect(status).toHaveTextContent(/LAB-5 3\.975,25/);
    expect(within(status).getByRole("img", { name: "Andamento di LAB-2" })).toBeInTheDocument();
    expect(screen.getByRole("status", { name: "Prossima notte" })).toHaveTextContent("Prossima notte: oggi alle 22:40");
    const night = screen.getByRole("region", { name: "Ultima notte" });
    expect(night).toHaveTextContent("07/12");
    expect(night).toHaveTextContent("2 ok");
    expect(night).toHaveTextContent("1 codice in errore");
    expect(within(night).getByText("KeyError: 'AAPL'")).toBeInTheDocument();
  });

  it("a cage down, the night running, an empty lab", async () => {
    body = lab({
      groups: [
        { key: "in_prova", count: 0, more: 0, items: [] },
        { key: "attive", count: 0, more: 0, items: [] },
        { key: "scartate", count: 0, more: 0, items: [] },
      ],
      runs: [],
      night: null,
      night_running: true,
      cage: { status: "attenzione", summary: "Laboratorio: gabbia ferma nella notte del 07/12", up: false, queued_jobs: 3 },
      laboratorio: null,
    });
    render(<LabScreen />);
    const status = await screen.findByRole("status", { name: "Stato del Laboratorio" });
    expect(status).toHaveTextContent("Gabbia ferma");
    expect(status).toHaveTextContent("3 lavori in coda");
    expect(screen.getByRole("status", { name: "Prossima notte" })).toHaveTextContent("Notte in corso");
    expect(screen.getByText("Nessuna strategia in prova")).toBeInTheDocument();
    expect(screen.getByText("Nessuna strategia attiva")).toBeInTheDocument();
    expect(screen.getByText("Nessuna strategia scartata")).toBeInTheDocument();
    expect(screen.getByText("Nessuna prova ancora")).toBeInTheDocument();
    expect(screen.getByText("Nessuna notte ancora")).toBeInTheDocument();
  });

  it("the usage guard in one line", async () => {
    body = lab();
    const { unmount } = render(<LabScreen />);
    const line = await screen.findByRole("status", { name: "Guardia del consumo" });
    expect(line).toHaveTextContent("Ricerca notturna attiva · settimana 42%, si ferma oltre il 70%");
    unmount();
    body = lab({ guard: { threshold: 75, week_pct: 77.4, state: "pausa", since: "2026-12-07T20:40:00Z", stale: true, data_old: true } });
    const second = render(<LabScreen />);
    const paused = await screen.findByRole("status", { name: "Guardia del consumo" });
    expect(paused).toHaveTextContent("Ricerca notturna in pausa per consumo dal 07/12 21:40 · settimana 77%, si ferma oltre il 75%");
    expect(paused).toHaveTextContent("dato vecchio");
    expect(paused).toHaveTextContent("guardia senza controlli recenti");
    second.unmount();
    body = lab({ guard: { threshold: 70, week_pct: null, state: null, since: null, stale: true, data_old: true } });
    render(<LabScreen />);
    expect(await screen.findByRole("status", { name: "Guardia del consumo" })).toHaveTextContent("Guardia del consumo: nessun controllo ancora · si ferma oltre il 70%");
  });

  it("the usage guard paused for the 5 hours", async () => {
    const resets = new Date(Date.now() + 2 * 3600_000).toISOString();
    body = lab({
      guard: {
        threshold: 70, week_pct: 41.6, state: "pausa", since: "2026-12-07T20:40:00Z", stale: false, data_old: false,
        five_hour_threshold: 95, five_hour_pct: 96.2, five_hour_resets_at: resets, paused_for: "five_hour",
      },
    });
    render(<LabScreen />);
    const line = await screen.findByRole("status", { name: "Guardia del consumo" });
    expect(line).toHaveTextContent(/^Ricerca notturna in pausa per le 5 ore fino alle (\d\d\/\d\d )?\d\d:\d\d · 5 ore 96%, si ferma oltre il 95%$/);
  });

  it("nothing to press: no buttons, no links", async () => {
    body = lab();
    render(<LabScreen />);
    await screen.findByRole("region", { name: "In prova" });
    expect(screen.queryAllByRole("button")).toHaveLength(0);
    expect(screen.queryAllByRole("link")).toHaveLength(0);
  });

  it("the next night in words", () => {
    const now = new Date("2026-12-08T14:00:00Z");
    expect(nextNightText("2026-12-08T21:40:00Z", now)).toBe("oggi alle 22:40");
    expect(nextNightText("2026-12-09T21:40:00Z", now)).toBe("domani alle 22:40");
    expect(nextNightText("2026-12-14T21:40:00Z", now)).toBe("lunedì 14/12 alle 22:40");
  });
});
