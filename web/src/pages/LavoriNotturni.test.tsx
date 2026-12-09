import { screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import type { LavoriNotturni, NightJob } from "@/api/types";
import { commonHandlers } from "@/test/handlers";
import { renderApp } from "@/test/render";
import { barStyle } from "@/lib/nightTimeline";

vi.mock("@/lib/ws", async (orig) => ({
  ...(await orig<typeof import("@/lib/ws")>()),
  useLiveSocket: () => ({ socket: null, status: "open" }),
}));

// the night of 7 → 8 December 2026: 21:00Z → 07:00Z (22:00 → 08:00 in Rome)
const job = (over: Partial<NightJob>): NightJob => ({
  id: "x",
  nome: "X",
  chi: "programma",
  agente: null,
  orario: "ogni giorno 03:30",
  cosa: "fa qualcosa",
  traccia: "job_runs",
  continuo: false,
  previsto: [],
  prossimo_avvio: null,
  esito: "ok",
  motivo: null,
  inizio: null,
  fine: null,
  durata_s: null,
  quantita: null,
  ...over,
});

const DATA: LavoriNotturni = {
  ora: "2026-12-08T14:00:00Z",
  notte: { inizio: "2026-12-07T21:00:00Z", fine: "2026-12-08T07:00:00Z", in_corso: false },
  paperclip: { letto_alle: "2026-12-08T13:58:00Z", errore: null },
  lavori: [
    job({
      id: "backup",
      nome: "Backup del database",
      cosa: "Copia il database",
      previsto: [{ inizio: "2026-12-08T02:30:00Z", fine: "2026-12-08T02:40:00Z" }],
      prossimo_avvio: "2026-12-09T02:30:00Z",
      inizio: "2026-12-08T02:30:10Z",
      fine: "2026-12-08T02:30:34Z",
      durata_s: 24,
      quantita: "27 MB",
    }),
    job({
      id: "storico_sestante",
      nome: "Storico a Sestante",
      orario: "ogni giorno 01:00–07:00",
      previsto: [{ inizio: "2026-12-08T00:00:00Z", fine: "2026-12-08T06:00:00Z" }],
      esito: "errore",
      motivo: "1 giorno rifiutato",
      inizio: "2026-12-08T00:03:00Z",
      fine: "2026-12-08T05:59:00Z",
      durata_s: 21360,
      quantita: "inviati 799 giorni a Sestante (di cui 720 reinviati)",
    }),
    job({
      id: "routine:r1",
      nome: "Sera del Laboratorio (23:10)",
      chi: "agente",
      agente: "Sperimentatore",
      orario: "ogni giorno 23:10 (trigger spento)",
      previsto: [{ inizio: "2026-12-07T22:10:00Z", fine: "2026-12-07T22:20:00Z" }],
      esito: "saltato",
      motivo: "trigger spento: la guardia del consumo ha messo in pausa la ricerca",
    }),
    job({ id: "prova_ripristino", nome: "Prova di ripristino", orario: "domenica 04:00", esito: "non_previsto", motivo: "non previsto stanotte" }),
    job({ id: "sentinella_sistema", nome: "Sentinella di sistema", orario: "sempre", continuo: true, previsto: [{ inizio: "2026-12-07T21:00:00Z", fine: "2026-12-08T07:00:00Z" }], quantita: "ultimo giro alle 15:10" }),
    job({ id: "pc_controllo", nome: "Controllo di Claude", chi: "PC", orario: "ogni 20 minuti", continuo: true, esito: "nessuna_traccia", motivo: "non lascia traccia nel portale" }),
  ],
  strategie: {
    globali: {
      kill_switch: false,
      blocco_globale: null,
      blocchi_portafoglio: [{ portafoglio: "Portafoglio Alpaca", motivo: "prova del blocco", dal: "2026-12-08T10:00:00Z" }],
      solo_chiusure: [],
      silenzio_telegram: "23:00–07:00",
    },
    gruppi: [
      {
        tipo: "laboratorio",
        nome: "Strategie del Laboratorio",
        quando: "Segnali alle 22:40, ordini dello Sperimentatore alle 23:10",
        regole: ["Al massimo 5 strategie sperimentali insieme (una in più è ignorata)"],
        portafogli: [
          {
            id: "p1",
            nome: "Laboratorio",
            codice: "LAB",
            stato: "attivo",
            conto: "simulato",
            limiti: [
              { nome: "Profilo di rischio", valore: "3 · Moderato" },
              { nome: "Perdita giornaliera massima", valore: "7%, poi solo chiusure fino a mezzanotte" },
            ],
          },
        ],
        voci: [{ nome: "LAB-3", stato: "sperimentale", dettaglio: "Compra BTC dopo tre giorni di rialzo", simboli: 2, crypto: true }],
        vuoto: null,
      },
      {
        tipo: "regole_automatiche",
        nome: "Regole automatiche (scalper)",
        quando: "Sempre, a mercato aperto: di notte solo i simboli crypto",
        regole: ["Una posizione alla volta per regola"],
        portafogli: [],
        voci: [],
        vuoto: "Nessuna regola automatica attiva",
      },
    ],
  },
};

const writes: string[] = [];
const server = setupServer(
  http.get("*/api/auth/me", () => HttpResponse.json({ email: "v@example.com", role: "viewer", totp_enabled: false })),
  http.get("*/api/kill-switch", () => HttpResponse.json({ on: false })),
  http.get("*/api/lavori-notturni", () => HttpResponse.json(DATA)),
  http.all("*/api/lavori-notturni*", ({ request }) => {
    writes.push(request.method);
    return new HttpResponse(null, { status: 405 });
  }),
  ...commonHandlers,
);
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());

describe("Lavori notturni", () => {
  it("is in the navigation for every user, in «Agenti» after «Decisioni e lezioni»", async () => {
    renderApp("/lavori-notturni");
    const nav = await screen.findByRole("navigation", { name: "Navigazione principale" });
    const links = within(within(nav).getByRole("group", { name: "Agenti" })).getAllByRole("link").map((a) => a.textContent);
    expect(links.indexOf("Lavori notturni")).toBe(links.indexOf("Decisioni e lezioni") + 1);
    expect(within(nav).getByRole("link", { name: "Lavori notturni" })).toHaveAttribute("href", "/lavori-notturni");
  });

  it("draws the night's timeline: one bar per planned job, the always-on ones apart", async () => {
    renderApp("/lavori-notturni");
    const timeline = await screen.findByRole("list", { name: "Linea del tempo della notte" });
    const rows = within(timeline).getAllByRole("listitem");
    // planned this night and not always on: in order of the API (backup, storico, Sera del Laboratorio)
    expect(rows.map((r) => within(r).getByTestId("bar-label").textContent)).toEqual([
      "Backup del database",
      "Storico a Sestante",
      "Sera del Laboratorio (23:10)",
    ]);
    expect(within(rows[1]).getByTestId("bar-actual")).toHaveAttribute("title", expect.stringContaining("errore"));
    expect(within(rows[2]).queryByTestId("bar-actual")).toBeNull(); // skipped: only the planned window
    expect(screen.getByText("22:00")).toBeInTheDocument();
    expect(screen.getByText("08:00")).toBeInTheDocument();
    expect(screen.getByText(/Sempre attivi/)).toHaveTextContent("Sentinella di sistema");
  });

  it("lists every job with its outcome, reason, duration and quantity", async () => {
    renderApp("/lavori-notturni");
    const table = await screen.findByRole("table", { name: "Lavori della notte" });
    const row = (name: string) => within(table).getByText(name).closest("tr")!;
    expect(within(row("Backup del database")).getByText("ok")).toBeInTheDocument();
    expect(row("Backup del database")).toHaveTextContent("27 MB");
    expect(row("Backup del database")).toHaveTextContent("< 1 min");
    expect(within(row("Storico a Sestante")).getByText("errore")).toBeInTheDocument();
    expect(row("Storico a Sestante")).toHaveTextContent("1 giorno rifiutato");
    expect(row("Storico a Sestante")).toHaveTextContent("5 h 56 min");
    expect(row("Sera del Laboratorio (23:10)")).toHaveTextContent("agente · Sperimentatore");
    expect(within(row("Sera del Laboratorio (23:10)")).getByText("saltato")).toBeInTheDocument();
    expect(within(row("Prova di ripristino")).getByText("non previsto")).toBeInTheDocument();
    expect(within(row("Controllo di Claude")).getByText("nessuna traccia")).toBeInTheDocument();
    expect(row("Backup del database")).toHaveTextContent("09/12 03:30"); // next start
  });

  it("shows the night strategies with their limits, read only", async () => {
    renderApp("/lavori-notturni");
    const section = await screen.findByRole("region", { name: "Strategie notturne" });
    expect(within(section).getByText("Strategie del Laboratorio")).toBeInTheDocument();
    expect(within(section).getByText("LAB-3")).toBeInTheDocument();
    expect(within(section).getByText("crypto: anche sab-dom")).toBeInTheDocument();
    expect(within(section).getByText("7%, poi solo chiusure fino a mezzanotte")).toBeInTheDocument();
    expect(within(section).getByText("Nessuna regola automatica attiva")).toBeInTheDocument();
    expect(within(section).getByText(/Kill-switch: spento/)).toBeInTheDocument();
    expect(within(section).getByText(/Portafoglio Alpaca: prova del blocco/)).toBeInTheDocument();
    expect(within(section).queryByRole("button")).toBeNull();
    expect(writes).toEqual([]);
  });

  it("a bar is placed in percent of the night", () => {
    const night = { inizio: "2026-12-07T21:00:00Z", fine: "2026-12-08T07:00:00Z", in_corso: false };
    expect(barStyle(night, "2026-12-08T02:00:00Z", "2026-12-08T03:00:00Z")).toEqual({ left: "50%", width: "10%" });
    // clipped to the night, with a visible minimum
    expect(barStyle(night, "2026-12-07T20:00:00Z", "2026-12-07T21:00:00Z")).toBeNull();
    expect(barStyle(night, "2026-12-08T06:59:00Z", "2026-12-08T09:00:00Z")).toEqual({ left: "99.4%", width: "0.6%" });
  });
});
