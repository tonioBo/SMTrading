import { screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import type { PcSensors } from "@/api/hooks/sensori";
import { commonHandlers } from "@/test/handlers";
import { renderApp } from "@/test/render";

vi.mock("@/lib/ws", async (orig) => ({
  ...(await orig<typeof import("@/lib/ws")>()),
  useLiveSocket: () => ({ socket: null, status: "open" }),
}));

const temp = (id: string, etichetta: string, valore: number, stato: "ok" | "attenzione" | "caldo", soglia = { attenzione: 80, caldo: 90 }) => ({
  id, etichetta, nome: etichetta, hardware: "hw", tipo: "Temperature" as const, unita: "°C", valore, minimo: valore - 5, massimo: valore + 5,
  ruolo: "x", stato, soglia, storia: true,
});

const OK: PcSensors = {
  aggiornato_at: "2026-12-11T11:55:00Z",
  letto_at: "2026-12-11T11:55:00Z",
  raggiungibile: true,
  errore: null,
  ogni_minuti: 5,
  verdetto: "ok",
  gruppi: [
    {
      chiave: "cpu", titolo: "Processore", hardware: ["Intel Core i5-10400"], spiegazione: "Il processore sotto 80 °C va bene.", stato: "ok",
      principali: [temp("/cpu/t", "Temperatura del processore", 61, "ok"), { ...temp("/cpu/p", "Consumo del processore", 33.9, "ok"), tipo: "Power", unita: "W", stato: null, soglia: null }],
      altri: [{ ...temp("/cpu/c1", "CPU Core #1", 60, "ok"), stato: null, soglia: null, storia: false }],
    },
    {
      chiave: "ventole", titolo: "Ventole", hardware: ["ASUS PRIME Z490M-PLUS"], spiegazione: "Le ventole …", stato: "ok",
      principali: [1, 2, 3, 4].map((n) => ({ ...temp(`/fan/${n}`, `Ventola ${n}`, 1100 + n, "ok"), tipo: "Fan" as const, unita: "RPM", ruolo: "ventola_case", stato: null, soglia: null })),
      altri: [],
    },
  ],
  storia: { "/cpu/t": [["2026-12-11T11:50:00Z", 60], ["2026-12-11T11:55:00Z", 61]] },
};

let body: PcSensors = OK;
const server = setupServer(
  http.get("*/api/sensori-pc", () => HttpResponse.json(body as unknown as Record<string, unknown>)),
  ...commonHandlers,
  http.get("*/api/dashboard", () => new HttpResponse(null, { status: 503 })),
  http.get("*/api/auth/me", () => HttpResponse.json({ email: "v@example.com", role: "viewer", totp_enabled: false })),
  http.get("*/api/kill-switch", () => HttpResponse.json({ on: false })),
);
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => {
  server.resetHandlers();
  body = OK;
});
afterAll(() => server.close());

describe("SensoriPc", () => {
  it("shows the verdict, the time and a card per part (a viewer reads it)", async () => {
    renderApp("/sensori-pc");
    expect(await screen.findByRole("heading", { name: "Sensori del PC" })).toBeInTheDocument();
    const summary = await screen.findByRole("region", { name: "Stato complessivo" });
    expect(within(summary).getByText("Tutto ok")).toBeInTheDocument();
    expect(within(summary).getByText("Temperature e ventole nella norma.")).toBeInTheDocument();
    expect(screen.getByText(/Ultimo aggiornamento \d\d:\d\d/)).toBeInTheDocument();
    const cpu = screen.getByRole("region", { name: "Processore" });
    expect(within(cpu).getByText("61 °C")).toHaveClass("text-gain");
    expect(within(cpu).getByText("33,9 W")).toBeInTheDocument();
    expect(within(cpu).getByText("Il processore sotto 80 °C va bene.")).toBeInTheDocument();
    expect(within(cpu).getByRole("img", { name: "Ultime 24 ore: Temperatura del processore" })).toBeInTheDocument();
    expect(within(cpu).getByText("Altri sensori (1)")).toBeInTheDocument();
    const fans = screen.getByRole("region", { name: "Ventole" });
    expect(within(fans).getAllByText(/^Ventola \d$/).map((e) => e.textContent)).toEqual(["Ventola 1", "Ventola 2", "Ventola 3", "Ventola 4"]);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("colours a hot value and lists it on top", async () => {
    body = {
      ...OK,
      verdetto: "caldo",
      gruppi: [{ ...OK.gruppi[0], stato: "caldo", principali: [temp("/cpu/t", "Temperatura del processore", 92, "caldo")] }],
    };
    renderApp("/sensori-pc");
    const summary = await screen.findByRole("region", { name: "Stato complessivo" });
    expect(within(summary).getByText("Caldo")).toBeInTheDocument();
    expect(within(summary).getByText("Processore: Temperatura del processore 92 °C")).toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "Processore" })).getByText("92 °C")).toHaveClass("text-loss");
  });

  it("says clearly when LibreHardwareMonitor does not answer, keeping the last reading", async () => {
    body = { ...OK, raggiungibile: false, errore: "connessione non riuscita (ConnectError)", aggiornato_at: "2026-12-11T12:00:00Z" };
    renderApp("/sensori-pc");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("LibreHardwareMonitor non risponde (connessione non riuscita (ConnectError)).");
    expect(alert).toHaveTextContent("ultima lettura riuscita");
    expect(screen.getByRole("region", { name: "Processore" })).toBeInTheDocument();
  });

  it("before the first reading", async () => {
    body = { ...OK, aggiornato_at: null, letto_at: null, raggiungibile: false, verdetto: "sconosciuto", gruppi: [], storia: {} };
    renderApp("/sensori-pc");
    expect(await screen.findByText(/Nessuna lettura ancora/)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});
