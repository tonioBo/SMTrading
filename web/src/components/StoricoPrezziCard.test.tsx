import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import type { StoricoStatus } from "@/api/hooks/storico";
import { createQueryClient } from "@/queryClient";
import { StoricoPrezziCard } from "./StoricoPrezziCard";

const kind = (over: Partial<StoricoStatus["recupero"]["1d"]>) => ({
  simboli: 0, fatti: 0, da_fare: 0, errori: 0, candele: 0, chiamate: 0, con_nota: 0, fino_a: null, obiettivo: null, percentuale: null, ...over,
});

const STATUS: StoricoStatus = {
  attivo: true,
  spazio: {
    price_ticks: { byte: 3 * 1024 * 1024 * 1024, righe_stimate: 12_000_000, partizioni: 4 },
    bars_1m: { byte: 512 * 1024 * 1024, righe_stimate: 4_000_000, partizioni: 17 },
    bars_1d: { byte: 200 * 1024 * 1024, righe_stimate: 2_300_000, partizioni: 14 },
  },
  byte_totali: 3 * 1024 * 1024 * 1024 + 712 * 1024 * 1024,
  recupero: {
    "1d": kind({ simboli: 900, fatti: 450, da_fare: 450, candele: 1_100_000, chiamate: 450, percentuale: 50 }),
    "1m": kind({ simboli: 900, fatti: 9, da_fare: 880, errori: 11, candele: 2_000_000, chiamate: 1200, percentuale: 1, fino_a: "2026-10-01T00:00:00+00:00", con_nota: 3 }),
  },
  aggiornamento_serale: { giorno: "2026-12-01", aggiornati: 899, simboli: 900 },
  righe_oggi: { prezzi: 123456, "1m": 7890, "1d": 900 },
  scrittura: [{ processo: "worker", prezzi: { in_coda: 12, tenuti: 1, uguali: 1, scartati: 0, scritti: 100000, errori: 0 }, candele: { in_coda: 0, scartati: 0, scritti: 50, errori: 0 }, at: "2026-12-02T10:00:00Z" }],
  ultima_passata: { at: "2026-12-02T05:00:00+00:00", flusso: "sip" },
  obiettivi: { anni_1d: 40, giorni_1m: 365, giorni_1m_seguiti: 1825, flusso: "sip" },
};

const server = setupServer(http.get("*/api/storico-prezzi/stato", () => HttpResponse.json(STATUS)));
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterAll(() => server.close());

describe("StoricoPrezziCard", () => {
  it("shows space, rows of today, backfill and writers", async () => {
    render(
      <QueryClientProvider client={createQueryClient()}>
        <StoricoPrezziCard />
      </QueryClientProvider>,
    );
    const card = await screen.findByRole("region", { name: "Storico dei prezzi" });
    expect(await within(card).findByText("attivo")).toBeInTheDocument();
    const space = within(card).getByRole("list", { name: "Spazio" });
    expect(space).toHaveTextContent("Prezzi ricevuti: 3 GB, circa 12.000.000 righe");
    expect(card).toHaveTextContent("Scritte oggi: 123.456 prezzi, 7890 candele al minuto, 900 giornaliere");
    const rec = within(card).getByRole("list", { name: "Recupero" });
    expect(rec).toHaveTextContent("Giornaliere (fin dove c'è, al massimo 40 anni): 50% dei simboli · 450 fatti, 450 da fare");
    expect(rec).toHaveTextContent("Al minuto (1 anno per tutto il catalogo, 5 anni per i titoli seguiti): 1% dei simboli · 9 fatti, 880 da fare, 11 in errore");
    expect(rec).toHaveTextContent("arrivato al 01/10/2026 · 3 con una nota");
    expect(card).toHaveTextContent("Aggiornamento serale delle giornaliere (01/12/2026): 899 di 900 simboli");
    expect(card).toHaveTextContent("worker 100.000 prezzi scritti, 12 in coda");
    expect(card).toHaveTextContent("Candele delle azioni USA: tutte le borse (flusso completo)");
  });
});
