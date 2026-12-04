import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it } from "vitest";
import type { StoricoNeurograph as Setting } from "@/api/hooks/storico";
import { createQueryClient } from "@/queryClient";
import { StoricoNeurograph } from "./StoricoNeurograph";

let setting: Setting;
let puts: Record<string, unknown>[] = [];

const server = setupServer(
  http.get("*/api/storico-prezzi/neurograph", () => HttpResponse.json(setting)),
  http.put("*/api/storico-prezzi/neurograph", async ({ request }) => {
    const body = (await request.json()) as Record<string, unknown>;
    puts.push(body);
    setting = { ...setting, ...body };
    return HttpResponse.json(setting);
  }),
);
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => {
  server.resetHandlers();
  puts = [];
});
afterAll(() => server.close());

function section(chiave = true) {
  setting = {
    on: false,
    tipi: ["1d", "1m"],
    tipi_ammessi: ["1d", "1m", "prezzi", "notizie", "macro", "sentimento", "previsioni", "eventi"],
    chiave,
    stato: {
      tipi: {
        "1d": { confermati: 3650, da_rimandare: 2, rifiutati: 0, ultimo_giorno: "2026-12-01" },
        "1m": { confermati: 12, da_rimandare: 0, rifiutati: 1, ultimo_giorno: "2026-11-30" },
        prezzi: { confermati: 0, da_rimandare: 0, rifiutati: 0, ultimo_giorno: null },
        notizie: { confermati: 2, da_rimandare: 0, rifiutati: 0, ultimo_giorno: "2026-12-03" },
      },
      ultimo_invio: { tipo: "1m", giorno: "2026-11-30", versione: 1, esito: "confirmed", http: 201, righe: 98000, messaggio: "ok", at: "2026-12-02T02:00:00+00:00" },
    },
  };
  return render(
    <QueryClientProvider client={createQueryClient()}>
      <StoricoNeurograph />
    </QueryClientProvider>,
  );
}

describe("StoricoNeurograph", () => {
  it("shows the setting and what was sent, turns it on", async () => {
    const user = userEvent.setup();
    section();
    const sw = await screen.findByRole("switch", { name: "Storico dei prezzi e dei dati per il Sestante" });
    expect(sw).not.toBeChecked();
    expect(screen.getByLabelText("candele giornaliere")).toBeChecked();
    expect(screen.getByLabelText("tutti i prezzi ricevuti (file grandi)")).not.toBeChecked();
    const stato = screen.getByTestId("storico-neurograph-stato");
    expect(stato).toHaveTextContent("candele giornaliere: 3650 giorni ricevuti (l'ultimo del 01/12/2026), 2 da rimandare");
    expect(stato).toHaveTextContent("candele al minuto: 12 giorni ricevuti (l'ultimo del 30/11/2026), 1 rifiutati");
    expect(stato).toHaveTextContent("Ultimo invio: candele al minuto del 30/11/2026 · ricevuto · 98.000 righe");
    expect(screen.queryByRole("status")).toBeNull();
    await user.click(sw);
    await waitFor(() => expect(puts).toEqual([{ on: true }]));
  });

  it("saves the chosen kinds and warns without the key", async () => {
    const user = userEvent.setup();
    section(false);
    expect(await screen.findByRole("status")).toHaveTextContent("Manca la chiave");
    await user.click(screen.getByLabelText("tutti i prezzi ricevuti (file grandi)"));
    await user.click(screen.getByLabelText("candele al minuto"));
    await user.click(screen.getByRole("button", { name: "Salva" }));
    await waitFor(() => expect(puts).toEqual([{ tipi: ["1d", "prezzi"] }]));
  });

  it("offers the kept data off until chosen", async () => {
    const user = userEvent.setup();
    section();
    const news = await screen.findByLabelText("notizie (titolo, sito, ora, link, simboli)");
    expect(news).not.toBeChecked();
    expect(screen.getByLabelText("calendario e trimestrali")).not.toBeChecked();
    expect(screen.getByTestId("storico-neurograph-stato")).toHaveTextContent(
      "notizie (titolo, sito, ora, link, simboli): 2 giorni ricevuti (l'ultimo del 03/12/2026)",
    );
    await user.click(news);
    await user.click(screen.getByLabelText("calendario e trimestrali"));
    await user.click(screen.getByRole("button", { name: "Salva" }));
    await waitFor(() => expect(puts).toEqual([{ tipi: ["1d", "1m", "notizie", "eventi"] }]));
  });
});
