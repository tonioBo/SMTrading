import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { GpuNotizia, GpuStatus } from "@/api/hooks/gpu";
import ElaborazioniGpu from "./ElaborazioniGpu";

const hooks = vi.hoisted(() => ({ useGpu: vi.fn(), useGpuNews: vi.fn(), mutate: vi.fn() }));
vi.mock("@/api/hooks/gpu", async (orig) => ({
  ...(await orig<typeof import("@/api/hooks/gpu")>()),
  useGpu: hooks.useGpu,
  useGpuNews: hooks.useGpuNews,
  useSaveGpuSwitches: () => ({ mutate: hooks.mutate, isPending: false, error: null }),
}));

const NEWS: GpuNotizia = {
  id: 7, news_id: 70, titolo: "Tesla, Barclays taglia il giudizio", link: "https://example.test/7", fonte: "Yahoo",
  pubblicata: "2026-12-08T14:00:00Z", simbolo: "TSLA", simbolo_modello: "TSLA", etichette: ["TSLA"],
  tipo: "giudizio_analisti", direzione: "negativa", importanza: 3, grave_modello: true, grave_regola: true,
  motivo: "Barclays declassa", avviso: "inviato", classificata: "2026-12-08T14:05:00Z",
};

function status(over: Partial<GpuStatus> = {}): GpuStatus {
  return {
    interruttori: { modello: false, classificazione: false, sentinella: false, recupero: false },
    modello: { indirizzo: "http://host.docker.internal:8091", nome: "qwen3-4b-instruct-2507", versione: "r2-libero-1|qwen3-4b-instruct-2507",
      raggiungibile: null, caricato: null, controllato_at: null, ultima_risposta: null, irraggiungibile_da: null, ultimo_errore: null },
    classificazione: { ultimo_giro: null, in_coda: 4, oggi: 12, errori_oggi: 1, gravi_oggi: 2, secondi_per_notizia: 1.8,
      ogni_minuti: 15, massimo_per_giro: 60 },
    sentinella: { cieca: "spenta", da: null, avvisi_oggi: 1, ultime_gravi: [NEWS] },
    recupero: { fatte: 100, da_fare: 4400, finestra: "00:30–06:30", per_minuto: 15, ultima_notte: null },
    ...over,
  };
}

function show() {
  render(<MemoryRouter><ElaborazioniGpu /></MemoryRouter>);
}

beforeEach(() => {
  hooks.mutate.mockReset();
  hooks.useGpuNews.mockReturnValue({ data: { items: [NEWS], prossimo: null }, isLoading: false });
});

describe("Elaborazioni GPU", () => {
  it("shows the cards with everything off after deploy", () => {
    hooks.useGpu.mockReturnValue({ data: status(), isLoading: false });
    show();
    expect(screen.getByRole("heading", { name: "Elaborazioni GPU" })).toBeInTheDocument();
    expect(screen.getByText("qwen3-4b-instruct-2507")).toBeInTheDocument();
    expect(screen.getByTestId("gpu-coda")).toHaveTextContent("4");
    expect(screen.getByTestId("gpu-recupero")).toHaveTextContent("100 fatte, 4.400 da fare");
    // the job switches wait for the master
    expect(screen.getByRole("switch", { name: "Modello locale" })).not.toBeDisabled();
    expect(screen.getByRole("switch", { name: "Classificazione delle notizie" })).toBeDisabled();
    expect(screen.getAllByText("Tesla, Barclays taglia il giudizio").length).toBeGreaterThan(0);
  });

  it("asks before switching and sends only that switch", async () => {
    hooks.useGpu.mockReturnValue({ data: status(), isLoading: false });
    show();
    await userEvent.click(screen.getByRole("switch", { name: "Modello locale" }));
    expect(hooks.mutate).not.toHaveBeenCalled();
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText(/Accendere il modello locale/)).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Accendi" }));
    expect(hooks.mutate.mock.calls[0][0]).toEqual({ modello: true });
  });

  it("tells a blind sentinel", () => {
    hooks.useGpu.mockReturnValue({ data: status({
      interruttori: { modello: true, classificazione: true, sentinella: true, recupero: false },
      sentinella: { cieca: "ferma", da: "2026-12-08T12:00:00Z", avvisi_oggi: 0, ultime_gravi: [] },
    }), isLoading: false });
    show();
    expect(screen.getByTestId("gpu-cieca")).toHaveTextContent(/ferma/);
    expect(screen.getByRole("switch", { name: "Classificazione delle notizie" })).not.toBeDisabled();
  });

  it("filters the classified news", async () => {
    hooks.useGpu.mockReturnValue({ data: status(), isLoading: false });
    show();
    await userEvent.selectOptions(screen.getByLabelText("Tipo"), "giudizio_analisti");
    expect(hooks.useGpuNews).toHaveBeenLastCalledWith(expect.objectContaining({ tipo: "giudizio_analisti" }));
    await userEvent.selectOptions(screen.getByLabelText("Importanza"), "3");
    await userEvent.type(screen.getByLabelText("Cerca nel titolo"), "Barclays");
    expect(hooks.useGpuNews).toHaveBeenLastCalledWith(
      expect.objectContaining({ tipo: "giudizio_analisti", importanza: "3", q: "Barclays" }));
  });
});
