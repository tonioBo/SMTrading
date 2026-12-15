import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it } from "vitest";
import type { RaccoltaSetting, RaccoltaStatus } from "@/api/hooks/neurographRaccolta";
import { createQueryClient } from "@/queryClient";
import { NeurographRaccolta } from "./NeurographRaccolta";

const ALL = ["bars", "bars1m", "news", "fundamentals", "calendar", "fx", "quote", "search", "screener", "fonti"];
let setting: RaccoltaSetting;
let puts: Record<string, unknown>[] = [];
const STATUS: RaccoltaStatus = {
  righe_in_attesa: 12345, piu_vecchia: "2026-12-01T10:00:00+00:00", parti_oggi: 7, byte_inviati_oggi: 3 * 1024 * 1024,
  byte_in_attesa: 5 * 1024 * 1024, byte_max: 1024 * 1024 * 1024,
  scartati: { coda_piena: 3, stream_pieno: 2 }, attiva: true,
  ultimo_invio: { at: "2026-12-02T01:00:00+00:00", giorno: "2026-12-01", parte: "1764633600123000", esito: "confirmed", http: 201, righe: 900, byte: 4096, messaggio: "ok" },
};

const server = setupServer(
  http.get("*/api/neurograph-raccolta", () => HttpResponse.json(setting)),
  http.get("*/api/neurograph-raccolta/stato", () => HttpResponse.json(STATUS)),
  http.put("*/api/neurograph-raccolta", async ({ request }) => {
    const body = (await request.json()) as Record<string, unknown>;
    puts.push(body);
    setting = { ...setting, ...body };
    return HttpResponse.json(setting);
  }),
);
beforeAll(() => server.listen({ onUnhandledRequest: "bypass" }));
afterEach(() => {
  server.resetHandlers();
  puts = [];
});
afterAll(() => server.close());

function section() {
  setting = { on: false, capacita: ["bars", "news", "fundamentals", "calendar", "fx", "fonti"], fornitori_esclusi: [], capacita_ammesse: ALL, chiave: true };
  return render(
    <QueryClientProvider client={createQueryClient()}>
      <NeurographRaccolta />
    </QueryClientProvider>,
  );
}

describe("NeurographRaccolta", () => {
  it("shows the setting and the status, turns it on", async () => {
    const user = userEvent.setup();
    section();
    const sw = await screen.findByRole("switch", { name: "Raccolta per il Sestante" });
    expect(sw).not.toBeChecked();
    expect(screen.getByLabelText("barre (orarie, giornaliere…)")).toBeChecked();
    expect(screen.getByLabelText("barre al minuto (le manda già barre1m)")).not.toBeChecked();
    expect(screen.getByLabelText("quote estese (pre e post mercato)")).not.toBeChecked();
    expect(await screen.findByText(/In attesa di invio/)).toHaveTextContent("12.345 righe, 5 MB su 1.024 MB al massimo");
    expect(screen.getByText(/Inviati oggi/)).toHaveTextContent("Inviati oggi: 3 MB in 7 pezzi");
    expect(screen.getByText(/Non tenute/)).toHaveTextContent("coda piena (troppe copie in attesa) 3");
    expect(screen.getByText(/Non tenute/)).toHaveTextContent("arretrato pieno (il Sestante non riceve da ore) 2");
    expect(screen.getByText(/Ultimo invio/)).toHaveTextContent("01/12/2026 pezzo 1764633600123000 · confermato");
    expect(screen.getByTestId("raccolta")).not.toHaveTextContent(/tetto/i);
    await user.click(sw);
    await waitFor(() => expect(puts).toEqual([{ on: true }]));
  });

  it("saves the chosen data", async () => {
    const user = userEvent.setup();
    section();
    await user.click(await screen.findByLabelText("notizie"));
    await user.click(screen.getByLabelText("screener"));
    await user.click(screen.getByLabelText("barre al minuto (le manda già barre1m)"));
    await user.click(screen.getByRole("button", { name: "Salva" }));
    await waitFor(() => expect(puts).toHaveLength(1));
    expect(puts[0]).toEqual({ capacita: ["bars", "bars1m", "fundamentals", "calendar", "fx", "screener", "fonti"], fornitori_esclusi: [] });
  });
});
