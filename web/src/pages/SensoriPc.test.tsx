import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import type { PcSensor, PcSensors } from "@/api/hooks/sensori";
import { commonHandlers } from "@/test/handlers";
import { renderApp } from "@/test/render";
import { FAN_PCT_HINT } from "@/lib/sensori";

vi.mock("@/lib/ws", async (orig) => ({
  ...(await orig<typeof import("@/lib/ws")>()),
  useLiveSocket: () => ({ socket: null, status: "open" }),
}));

const base = (over: Partial<PcSensor>): PcSensor => ({
  id: "/x", etichetta: "x", nome: "x", hardware: "hw", tipo: "Temperature", unita: "°C", valore: 0, minimo: null, massimo: null,
  ruolo: null, stato: null, soglia: null, storia: false, ...over,
});
const temp = (id: string, etichetta: string, valore: number, stato: "ok" | "attenzione" | "caldo", ruolo = "cpu_package", soglia = { attenzione: 80, caldo: 90 }) =>
  base({ id, etichetta, nome: etichetta, valore, minimo: valore - 5, massimo: valore + 5, ruolo, stato, soglia, storia: true });
const caseFan = (n: number, valore: number, massimo = 1500) =>
  base({ id: `/fan/${n}`, etichetta: `Ventola ${n}`, tipo: "Fan", unita: "RPM", ruolo: "ventola_case", valore, massimo });
const fanPct = (n: number, valore: number) => base({ id: `/ctl/${n}`, etichetta: `Ventola ${n} (%)`, tipo: "Control", unita: "%", ruolo: "ventola_case_pct", valore });

const gpuGroup = (rpm: number, load: number, t = 46): PcSensors["gruppi"][number] => ({
  chiave: "gpu", titolo: "Scheda video", hardware: ["NVIDIA GeForce RTX 5060 Ti"], spiegazione: "La scheda video sotto 80 °C va bene.", stato: "ok",
  principali: [
    temp("/gpu/t", "Temperatura della scheda video", t, "ok", "gpu_core", { attenzione: 80, caldo: 87 }),
    base({ id: "/gpu/l", etichetta: "Carico della scheda video", tipo: "Load", unita: "%", ruolo: "gpu_carico", valore: load }),
    base({ id: "/gpu/w", etichetta: "Consumo della scheda video", tipo: "Power", unita: "W", ruolo: "gpu_potenza", valore: 20.4 }),
    base({ id: "/gpu/f", etichetta: "Ventola della scheda video", tipo: "Fan", unita: "RPM", ruolo: "gpu_ventola", valore: rpm, massimo: 1500 }),
    base({ id: "/gpu/fp", etichetta: "Ventola della scheda video (%)", tipo: "Control", unita: "%", ruolo: "gpu_ventola_pct", valore: rpm ? 40 : 0 }),
  ],
  altri: [],
});

const OK: PcSensors = {
  aggiornato_at: "2026-12-11T11:55:00Z",
  letto_at: "2026-12-11T11:55:00Z",
  raggiungibile: true,
  errore: null,
  ogni_minuti: 1,
  verdetto: "ok",
  gruppi: [
    {
      chiave: "cpu", titolo: "Processore", hardware: ["Intel Core i5-10400"], spiegazione: "Il processore sotto 80 °C va bene.", stato: "ok",
      principali: [
        temp("/cpu/t", "Temperatura del processore", 61, "ok"),
        base({ id: "/cpu/p", etichetta: "Consumo del processore", tipo: "Power", unita: "W", ruolo: "cpu_potenza", valore: 33.9, massimo: 90 }),
        base({ id: "/cpu/l", etichetta: "Carico del processore", tipo: "Load", unita: "%", ruolo: "cpu_carico", valore: 12 }),
      ],
      altri: [base({ id: "/cpu/c1", etichetta: "CPU Core #1", valore: 60 })],
    },
    gpuGroup(0, 3),
    {
      chiave: "ventole", titolo: "Ventole", hardware: ["ASUS PRIME Z490M-PLUS"], spiegazione: "Le ventole del case girano di solito tra 800 e 2000 giri al minuto.", stato: "ok",
      principali: [caseFan(1, 1200), caseFan(2, 1100), caseFan(3, 950), caseFan(4, 600)],
      altri: [fanPct(1, 45), fanPct(2, 40), fanPct(3, 35), fanPct(4, 30)],
    },
  ],
  periodo: "24h",
  storia: {
    "/cpu/t": [["2026-12-11T11:50:00Z", 70], ["2026-12-11T11:55:00Z", 72]],
    "/gpu/t": [["2026-12-11T11:50:00Z", 45], ["2026-12-11T11:55:00Z", 46]],
  },
  estremi: { "/cpu/t": [55, 72] },
};

let body: PcSensors = OK;
const periods: string[] = [];
const server = setupServer(
  http.get("*/api/sensori-pc", ({ request }) => {
    const p = new URL(request.url).searchParams.get("periodo") ?? "";
    periods.push(p);
    return HttpResponse.json({ ...body, periodo: p || "24h" } as unknown as Record<string, unknown>);
  }),
  ...commonHandlers,
  http.get("*/api/dashboard", () => new HttpResponse(null, { status: 503 })),
  http.get("*/api/auth/me", () => HttpResponse.json({ email: "v@example.com", role: "viewer", totp_enabled: false })),
  http.get("*/api/kill-switch", () => HttpResponse.json({ on: false })),
);
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
const realMatchMedia = window.matchMedia;
afterEach(() => {
  server.resetHandlers();
  body = OK;
  periods.length = 0;
  window.matchMedia = realMatchMedia;
});
afterAll(() => server.close());

function reduceMotion() {
  window.matchMedia = ((query: string) => ({
    matches: query.includes("prefers-reduced-motion"),
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => true,
  })) as unknown as typeof window.matchMedia;
}

const rotor = (fan: HTMLElement) => within(fan).getByTestId("fan-rotor");

describe("SensoriPc", () => {
  it("shows the hero: verdict, time, a live dot and the chips (a viewer reads it)", async () => {
    renderApp("/sensori-pc");
    expect(await screen.findByRole("heading", { name: "Sensori del PC" })).toBeInTheDocument();
    const hero = await screen.findByRole("region", { name: "Stato complessivo" });
    expect(within(hero).getByText("Tutto ok")).toHaveClass("text-gain");
    expect(within(hero).getByText("Temperature e ventole nella norma.")).toBeInTheDocument();
    expect(within(hero).getByText(/Ultimo aggiornamento (\d\d\/\d\d )?\d\d:\d\d/)).toBeInTheDocument();
    expect(within(hero).getByTestId("pulse")).toHaveClass("sensori-ping");
    const chips = within(hero).getByRole("list", { name: "In breve" });
    expect(within(chips).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["Processore61 °C", "Scheda video46 °C", "Consumo54 W"]);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("turns each fan at a speed following its RPM; the GPU's at rest is still and says so", async () => {
    renderApp("/sensori-pc");
    const fans = await screen.findByRole("region", { name: "Ventole" });
    expect(within(fans).getAllByText(/^Ventola \d$/).map((e) => e.textContent)).toEqual(["Ventola 1", "Ventola 2", "Ventola 3", "Ventola 4"]);
    const f1 = within(fans).getByTestId("ventola-/fan/1");
    expect(rotor(f1)).toHaveAttribute("data-moving", "true");
    expect(rotor(f1)).toHaveClass("animate-spin");
    expect(rotor(f1).style.animationDuration).toBe("1s"); // 1200 giri/min
    expect(rotor(within(fans).getByTestId("ventola-/fan/4")).style.animationDuration).toBe("2s"); // 600: slower
    expect(within(f1).getByText("potenza richiesta 45 %")).toBeInTheDocument();
    expect(within(f1).getByText("potenza richiesta 45 %")).toHaveAttribute("title", FAN_PCT_HINT);
    expect(within(f1).getByRole("img", { name: "Ventola 1: 1200 giri/min, potenza richiesta 45 %" })).toBeInTheDocument();
    const gpu = within(fans).getByTestId("ventola-/gpu/f");
    expect(rotor(gpu)).toHaveAttribute("data-moving", "false");
    expect(rotor(gpu)).not.toHaveClass("animate-spin");
    expect(within(gpu).getByText("ferma (a riposo)")).toBeInTheDocument();
    expect(within(gpu).getByRole("img").getAttribute("class")).toContain("text-muted");
  });

  it("the GPU's fan stopped under load while the card is cool is zero-RPM mode: neutral, not an alarm", async () => {
    // owner 11/12: 92 % load at 38 °C read «ferma mentre la scheda lavora» in red
    body = { ...OK, gruppi: OK.gruppi.map((g) => (g.chiave === "gpu" ? gpuGroup(0, 92, 38) : g)) };
    renderApp("/sensori-pc");
    const fans = await screen.findByRole("region", { name: "Ventole" });
    const gpu = within(fans).getByTestId("ventola-/gpu/f");
    expect(within(gpu).getByText("ferma (scheda fresca)")).toHaveClass("text-muted");
    expect(within(gpu).getByRole("img").getAttribute("class")).toContain("text-muted");
    expect(within(gpu).getByRole("img").getAttribute("class")).not.toContain("text-loss");
    expect(within(fans).queryByText("Attenzione")).not.toBeInTheDocument();
  });

  it("the GPU's fan stopped while the card is hot is an alarm", async () => {
    body = { ...OK, gruppi: OK.gruppi.map((g) => (g.chiave === "gpu" ? gpuGroup(0, 92, 65) : g)) };
    renderApp("/sensori-pc");
    const fans = await screen.findByRole("region", { name: "Ventole" });
    const gpu = within(fans).getByTestId("ventola-/gpu/f");
    expect(within(gpu).getByText("ferma con la scheda calda")).toHaveClass("text-loss");
  });

  it("a case fan that stopped is still, flagged, and listed on top", async () => {
    body = { ...OK, verdetto: "attenzione", gruppi: OK.gruppi.map((g) => (g.chiave === "ventole" ? { ...g, stato: "attenzione", principali: [caseFan(1, 1200), caseFan(2, 0)] } : g)) };
    renderApp("/sensori-pc");
    const hero = await screen.findByRole("region", { name: "Stato complessivo" });
    expect(within(hero).getByText("Attenzione")).toBeInTheDocument();
    expect(within(hero).getByText("Ventola 2 ferma (prima girava)")).toBeInTheDocument();
    const f2 = screen.getByTestId("ventola-/fan/2");
    expect(rotor(f2)).toHaveAttribute("data-moving", "false");
    expect(within(f2).getByText("ferma: prima girava")).toHaveClass("text-warn");
  });

  it("with «riduci movimento» nothing turns nor pulses", async () => {
    reduceMotion();
    renderApp("/sensori-pc");
    const fans = await screen.findByRole("region", { name: "Ventole" });
    for (const r of within(fans).getAllByTestId("fan-rotor")) {
      expect(r).toHaveAttribute("data-moving", "false");
      expect(r).not.toHaveClass("animate-spin");
    }
    expect(screen.queryByTestId("pulse")).not.toBeInTheDocument();
    expect(within(fans).getByRole("img", { name: "Ventola 1: 1200 giri/min, potenza richiesta 45 %" })).toBeInTheDocument();
  });

  it("shows the temperatures as gauges with their bands and the 24-hour extremes, power and load as bars", async () => {
    renderApp("/sensori-pc");
    const cpu = await screen.findByRole("region", { name: "Processore" });
    const gauge = within(cpu).getByTestId("sensore-/cpu/t");
    expect(within(gauge).getByText("61 °C")).toHaveClass("text-gain");
    expect(within(gauge).getByRole("img", { name: "Temperatura del processore: 61 °C, tutto ok (attenzione da 80 °C, caldo da 90 °C)" })).toBeInTheDocument();
    expect([...gauge.querySelectorAll("[data-band]")].map((b) => b.getAttribute("data-band"))).toEqual(["ok", "attenzione", "caldo"]);
    expect(within(gauge).getByText("24 h: min 55 °C · max 72 °C")).toBeInTheDocument();
    expect(within(cpu).getByRole("meter", { name: "Consumo del processore" })).toHaveAttribute("aria-valuetext", "33,9 W");
    expect(within(cpu).getByRole("meter", { name: "Carico del processore" })).toHaveAttribute("aria-valuemax", "100");
    expect(within(cpu).getByText("Il processore sotto 80 °C va bene.")).toBeInTheDocument();
    expect(within(cpu).getByText("Altri sensori (1)")).toBeInTheDocument();
    const gpu = screen.getByRole("region", { name: "Scheda video" });
    expect(within(gpu).queryByText(/Ventola/)).not.toBeInTheDocument(); // the GPU's fan is with the others
  });

  it("colours a hot value and lists it on top", async () => {
    body = {
      ...OK,
      verdetto: "caldo",
      gruppi: [{ ...OK.gruppi[0], stato: "caldo", principali: [temp("/cpu/t", "Temperatura del processore", 92, "caldo")] }],
    };
    renderApp("/sensori-pc");
    const hero = await screen.findByRole("region", { name: "Stato complessivo" });
    expect(within(hero).getByText("Caldo")).toHaveClass("text-loss");
    expect(within(hero).getByText("Processore: Temperatura del processore 92 °C")).toBeInTheDocument();
    expect(within(screen.getByTestId("sensore-/cpu/t")).getByText("92 °C")).toHaveClass("text-loss");
  });

  it("charts the temperatures with the threshold and switches the period", async () => {
    renderApp("/sensori-pc");
    const charts = await screen.findByRole("region", { name: "Andamento" });
    expect(within(charts).getByRole("img", { name: "Ultime 24 ore: Temperatura del processore" })).toBeInTheDocument();
    expect(within(charts).getByRole("img", { name: "Ultime 24 ore: Temperatura della scheda video" })).toBeInTheDocument();
    expect(within(screen.getByTestId("grafico-/cpu/t")).getByTestId("soglia")).toHaveTextContent("attenzione 80 °C"); // 72 °C: near
    expect(within(screen.getByTestId("grafico-/gpu/t")).queryByTestId("soglia")).not.toBeInTheDocument(); // 46 °C: far
    expect(within(charts).getByRole("button", { name: "24 ore" })).toHaveAttribute("aria-pressed", "true");
    expect(periods).toContain("24h");
    await act(async () => {
      fireEvent.click(within(charts).getByRole("button", { name: "7 giorni" }));
    });
    await waitFor(() => expect(periods).toContain("7g"));
    expect(await within(charts).findByRole("img", { name: "Ultimi 7 giorni: Temperatura del processore" })).toBeInTheDocument();
    expect(within(charts).getByRole("button", { name: "7 giorni" })).toHaveAttribute("aria-pressed", "true");
  });

  it("says clearly when LibreHardwareMonitor does not answer, keeping the last reading", async () => {
    body = { ...OK, raggiungibile: false, errore: "connessione non riuscita (ConnectError)", aggiornato_at: "2026-12-11T12:00:00Z" };
    renderApp("/sensori-pc");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("LibreHardwareMonitor non risponde (connessione non riuscita (ConnectError)).");
    expect(alert).toHaveTextContent("ultima lettura riuscita");
    expect(screen.getByRole("region", { name: "Processore" })).toBeInTheDocument();
    expect(screen.queryByTestId("pulse")).not.toBeInTheDocument(); // not live
  });

  it("before the first reading", async () => {
    body = { ...OK, aggiornato_at: null, letto_at: null, raggiungibile: false, verdetto: "sconosciuto", gruppi: [], storia: {}, estremi: {} };
    renderApp("/sensori-pc");
    expect(await screen.findByText(/Nessuna lettura ancora/)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Ventole" })).not.toBeInTheDocument();
  });
});
