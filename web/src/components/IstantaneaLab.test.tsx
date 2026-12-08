import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it } from "vitest";
import type { LabIstantanea } from "@/api/hooks/labIstantanea";
import { createQueryClient } from "@/queryClient";
import { IstantaneaLab } from "./IstantaneaLab";

let setting: LabIstantanea;
let puts: Record<string, unknown>[] = [];
const server = setupServer(
  http.get("*/api/lab-istantanea", () => HttpResponse.json(setting)),
  http.put("*/api/lab-istantanea", async ({ request }) => {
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
  setting = {
    sestante_on: false,
    titoli_sestante: 300,
    strumenti: ["forecast", "regime", "trend"],
    fondamentali: { giorno: "2026-12-08", righe: 3377 },
    sestante: { giorno: null, ok: 0, errori: 0, senza_barre: 0 },
  };
  return render(
    <QueryClientProvider client={createQueryClient()}>
      <IstantaneaLab />
    </QueryClientProvider>,
  );
}

describe("IstantaneaLab", () => {
  it("is off by default, says what it does and switches on", async () => {
    const user = userEvent.setup();
    section();
    const sw = await screen.findByRole("switch", {
      name: "Istantanea notturna per il laboratorio",
    });
    expect(sw).not.toBeChecked();
    expect(screen.getByTestId("istantanea-lab")).toHaveTextContent(
      "Istantanea notturna per il laboratorio: 300 titoli × 3 strumenti",
    );
    expect(screen.getByText(/Fondamentali/)).toHaveTextContent(
      "08/12/2026: 3.377 titoli",
    );
    expect(screen.getByText(/Risposte di Sestante/)).toHaveTextContent(
      "nessuna ancora",
    );
    await user.click(sw);
    await waitFor(() => expect(puts).toEqual([{ sestante_on: true }]));
    await waitFor(() => expect(sw).toBeChecked());
  });

  it("shows the symbols with too short a history apart from Sestante's errors", async () => {
    section();
    setting = {
      ...setting,
      sestante: { giorno: "2026-12-08", ok: 897, errori: 1, senza_barre: 2 },
    };
    expect(await screen.findByText(/Risposte di Sestante/)).toHaveTextContent(
      "08/12/2026: 897 ok, 1 errori di Sestante, 2 senza abbastanza barre (nessuna chiamata)",
    );
  });
});
