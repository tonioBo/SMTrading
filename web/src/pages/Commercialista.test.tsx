import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import type { ContoFiscale, Fascicolo } from "@/api/hooks/commercialista";
import { commonHandlers } from "@/test/handlers";
import { renderApp } from "@/test/render";

vi.mock("@/lib/ws", async (orig) => ({
  ...(await orig<typeof import("@/lib/ws")>()),
  useLiveSocket: () => ({ socket: null, status: "open" }),
}));
const salvati = vi.hoisted(() => vi.fn());
vi.mock("@/api/client", async (orig) => ({ ...(await orig<typeof import("@/api/client")>()), saveBlob: salvati }));

// everything here is made up
const CONTI: ContoFiscale[] = [
  { id: "a", nome: "Conto Uno", broker: "Alpaca", intestatario: "Anna", anni: [2027, 2026] },
  { id: "b", nome: "Conto Due", broker: "eToro", intestatario: "Bruno", anni: [2026] },
];
const base: Fascicolo = {
  anno: 2027, broker: "Alpaca", intestatario: "Anna", fine: "2027-03-31", parziale: true, bloccato: false, quadra: true,
  modelli: { anno: 2026, da_ricontrollare: true, testo: "I righi vanno ricontrollati sui modelli 2028." },
  in_breve: [{ voce: "Vendite", importo: "16,00 €", nota: "una sola vendita" }],
  mancano: ["Le operazioni fino al 31/12."],
  avvisi: [],
  controlli: [{ nome: "Cassa", esito: "ok", testo: "Uguale al centesimo." }],
  riquadri: [
    { modello: "730", rigo: "T11", colonna: "1", cosa: "Totale incassato", valore: "16", nota: "" },
    { modello: "730", rigo: "T13", colonna: "1", cosa: "Perdite prima", valore: "vuoto", nota: "" },
    { modello: "Redditi PF", rigo: "RT11", colonna: "1", cosa: "Totale incassato", valore: "17", nota: "" },
  ],
  quadratura: [{ voce: "Cassa del broker", importo: "999,98 $", nota: "" }],
  domande: [{ testo: "Cambio dell'ordine o del regolamento?", regola: "Giorno dell'ordine." }],
  regole: [{ regola: "Imposta 26%", fonte: "730 pag. 127" }],
};
const ETORO: Fascicolo = {
  ...base, anno: 2026, broker: "eToro", intestatario: "Bruno", quadra: false,
  mancano: ["Estratto conto eToro dall'apertura del conto."],
  avvisi: ["La cassa è stata corretta a mano."],
  controlli: [{ nome: "Cassa", esito: "no", testo: "Non quadra." }],
};
let role = "admin";
let scaricati: string[] = [];
const server = setupServer(
  http.get("*/api/auth/me", () =>
    HttpResponse.json({ email: "prova@example.com", totp_enabled: false, role, must_change_password: false })),
  http.get("*/api/kill-switch", () => HttpResponse.json({ on: false })),
  http.get("*/api/commercialista", () => HttpResponse.json({ promemoria: "Promemoria, non consulenza: prova.", conti: CONTI })),
  http.get("*/api/commercialista/a/:anno", ({ params }) => HttpResponse.json({ ...base, anno: Number(params.anno) })),
  http.get("*/api/commercialista/b/2026", () => HttpResponse.json(ETORO)),
  http.post("*/api/commercialista/:id/:anno/:tipo", ({ params }) => {
    scaricati.push(`${params.id}/${params.anno}/${params.tipo}`);
    return new HttpResponse("file", { headers: { "Content-Disposition": `attachment; filename="f.${params.tipo}"` } });
  }),
  ...commonHandlers,
);

beforeAll(() => server.listen({ onUnhandledRequest: "bypass" }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());
beforeEach(() => {
  role = "admin";
  scaricati = [];
  salvati.mockReset();
});

describe("Commercialista", () => {
  it("shows the newest year of the first account, always as a reminder and not advice", async () => {
    renderApp("/commercialista");
    expect(await screen.findByText(/Promemoria, non consulenza/)).toBeInTheDocument();
    expect(await screen.findByText("Dati parziali al 31/03/2027")).toBeInTheDocument();
    expect(screen.getByText("16,00 €")).toBeInTheDocument();
    expect(screen.getByText("Le operazioni fino al 31/12.")).toBeInTheDocument();
    expect(screen.getByText(/ricontrollati sui modelli 2028/)).toBeInTheDocument();
    expect(screen.getByText("Cambio dell'ordine o del regolamento?")).toBeInTheDocument();
    expect(screen.getByText(/Giorno dell'ordine\./)).toBeInTheDocument();
  });

  it("copies one box; an empty one has nothing to copy; the other form on its tab", async () => {
    const user = userEvent.setup();
    const scrivi = vi.spyOn(navigator.clipboard, "writeText");
    renderApp("/commercialista");
    await user.click(await screen.findByRole("button", { name: "Copia T11 colonna 1" }));
    expect(scrivi).toHaveBeenCalledWith("16");
    expect(screen.queryByRole("button", { name: "Copia T13 colonna 1" })).toBeNull();
    await user.click(screen.getByRole("tab", { name: "Redditi PF" }));
    await user.click(screen.getByRole("button", { name: "Copia RT11 colonna 1" }));
    expect(scrivi).toHaveBeenLastCalledWith("17");
  });

  it("eToro says clearly that it is partial and does not match, and what is missing", async () => {
    const user = userEvent.setup();
    renderApp("/commercialista");
    await user.selectOptions(await screen.findByLabelText("Conto"), "b");
    const avviso = await screen.findByRole("alert");
    expect(avviso).toHaveTextContent("Parziale, non quadra");
    expect(within(avviso).getByText(/Estratto conto eToro/)).toBeInTheDocument();
    expect(screen.getByText("La cassa è stata corretta a mano.")).toBeInTheDocument();
  });

  it("downloads the two files of the chosen account and year", async () => {
    const user = userEvent.setup();
    renderApp("/commercialista");
    await user.selectOptions(await screen.findByLabelText("Anno"), "2026");
    await user.click(await screen.findByRole("button", { name: "Scarica PDF" }));
    await vi.waitFor(() => expect(salvati).toHaveBeenCalledTimes(1));
    await user.click(screen.getByRole("button", { name: "Scarica Excel" }));
    await vi.waitFor(() => expect(scaricati).toEqual(["a/2026/pdf", "a/2026/xlsx"]));
  });

  it("who is not an admin sees nothing and asks nothing", async () => {
    role = "viewer";
    let chiesto = false;
    server.use(http.get("*/api/commercialista", () => {
      chiesto = true;
      return HttpResponse.json({}, { status: 403 });
    }));
    renderApp("/commercialista");
    expect(await screen.findByText(/Solo gli amministratori/)).toBeInTheDocument();
    expect(screen.queryByText("Anna")).toBeNull();
    expect(chiesto).toBe(false);
  });
});
