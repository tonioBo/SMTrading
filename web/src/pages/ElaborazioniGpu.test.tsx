import { waitFor, render, screen, within } from "@testing-library/react";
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

vi.mock("./PodcastCard", () => ({ PodcastCard: () => <div data-testid="podcast-card" /> }));
vi.mock("./GpuAdesso", () => ({ GpuAdesso: () => <div data-testid="gpu-adesso" /> }));
vi.mock("./GpuModelli", () => ({ GpuModelli: () => <div data-testid="gpu-modelli" /> }));
vi.mock("./FontiEuCard", () => ({ FontiEuCard: () => <div data-testid="fonti-eu-card" /> }));

const NEWS: GpuNotizia = {
  id: 7, news_id: 70, titolo: "Tesla, Barclays taglia il giudizio", link: "https://example.test/7", fonte: "Yahoo",
  pubblicata: "2026-12-08T14:00:00Z", simbolo: "TSLA", simbolo_modello: "TSLA", etichette: ["TSLA"],
  tipo: "giudizio_analisti", direzione: "negativa", importanza: 3, grave_modello: true, grave_regola: true,
  motivo: "Barclays declassa", avviso: "inviato", avviso_per: "portafoglio", classificata: "2026-12-08T14:05:00Z",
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
  return render(<MemoryRouter><ElaborazioniGpu /></MemoryRouter>);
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
    expect(screen.getByTestId("gpu-adesso")).toBeInTheDocument();
    expect(screen.getByTestId("gpu-modelli")).toBeInTheDocument();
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

  it("shows the conference calls' switch (uso 8, off) and sends only it", async () => {
    hooks.useGpu.mockReturnValue({ data: status({
      interruttori: { modello: true, classificazione: false, sentinella: false, recupero: false, conference_call: false },
    }), isLoading: false });
    show();
    const sw = screen.getByRole("switch", { name: "Conference call sui risultati" });
    expect(sw).not.toBeDisabled();
    await userEvent.click(sw);
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText(/Accendere la trascrizione e il riassunto delle conference call/)).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Accendi" }));
    expect(hooks.mutate.mock.calls[0][0]).toEqual({ conference_call: true });
  });

  it("shows the evening grave news switch (E10), usable with the model off, and sends only it", async () => {
    hooks.useGpu.mockReturnValue({ data: status({
      interruttori: { modello: false, classificazione: false, sentinella: false, recupero: false, notizie_sera: true },
    }), isLoading: false });
    show();
    const sw = screen.getByRole("switch", { name: "Notizie gravi della sera" });
    expect(sw).toBeChecked();
    expect(sw).not.toBeDisabled();
    await userEvent.click(sw);
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText(/Smettere di mandare la sera le notizie gravi/)).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Spegni" }));
    expect(hooks.mutate.mock.calls[0][0]).toEqual({ notizie_sera: false });
  });

  it("shows the protection of the agents (on), usable with the model off", async () => {
    hooks.useGpu.mockReturnValue({ data: status({
      interruttori: { modello: false, classificazione: false, sentinella: false, recupero: false, protezione_testi: true },
    }), isLoading: false });
    show();
    const sw = screen.getByRole("switch", { name: "Protezione dai testi ingannevoli" });
    expect(sw).toBeChecked();
    expect(sw).not.toBeDisabled();
    await userEvent.click(sw);
    const dialog = screen.getByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Spegni" }));
    expect(hooks.mutate.mock.calls[0][0]).toEqual({ protezione_testi: false });
  });

  it("shows the monthly report (off), usable with the model off: the comment has its fixed sentences", async () => {
    hooks.useGpu.mockReturnValue({ data: status({
      interruttori: { modello: false, classificazione: false, sentinella: false, recupero: false, resoconto_mensile: false },
    }), isLoading: false });
    show();
    const sw = screen.getByRole("switch", { name: "Resoconto mensile in PDF" });
    expect(sw).not.toBeChecked();
    expect(sw).not.toBeDisabled();
    await userEvent.click(sw);
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Accendi" }));
    expect(hooks.mutate.mock.calls[0][0]).toEqual({ resoconto_mensile: true });
  });

  it("E22: shows the switch of the press releases' PDFs (off), and hides it on an older backend", async () => {
    const base = { modello: true, classificazione: false, sentinella: false, recupero: false };
    hooks.useGpu.mockReturnValue({ data: status({ interruttori: { ...base, documenti_pdf: false } }), isLoading: false });
    const { unmount } = show();
    const sw = screen.getByRole("switch", { name: "PDF dei comunicati" });
    expect(sw).not.toBeChecked();
    await userEvent.click(sw);
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Accendi" }));
    expect(hooks.mutate.mock.calls[0][0]).toEqual({ documenti_pdf: true });
    unmount();
    hooks.useGpu.mockReturnValue({ data: status({ interruttori: base }), isLoading: false });
    show();
    expect(screen.queryByRole("switch", { name: "PDF dei comunicati" })).toBeNull();
  });

  it("shows the headlines in Italian (off), and hides them on an older backend", async () => {
    const base = { modello: true, classificazione: false, sentinella: false, recupero: false };
    hooks.useGpu.mockReturnValue({ data: status({ interruttori: { ...base, traduzione_notizie: false } }), isLoading: false });
    const { unmount } = show();
    const sw = screen.getByRole("switch", { name: "Notizie in italiano" });
    expect(sw).not.toBeChecked();
    await userEvent.click(sw);
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Accendi" }));
    expect(hooks.mutate.mock.calls[0][0]).toEqual({ traduzione_notizie: true });
    unmount();
    hooks.useGpu.mockReturnValue({ data: status({ interruttori: base }), isLoading: false });
    show();
    expect(screen.queryByRole("switch", { name: "Notizie in italiano" })).toBeNull();
  });

  it("shows the five pieces of information (16/12, off); internal dealing usable with the model off", async () => {
    hooks.useGpu.mockReturnValue({ data: status({
      interruttori: { modello: false, classificazione: false, sentinella: false, recupero: false, voci: false,
        dati_macro: false, banche_centrali: false, internal_dealing: false, legami: false },
    }), isLoading: false });
    show();
    for (const name of ["Voci non confermate", "Dati macro rispetto alle attese", "Banche centrali", "Legami tra aziende"]) {
      const sw = screen.getByRole("switch", { name });
      expect(sw).not.toBeChecked();
      expect(sw).toBeDisabled();
    }
    const insider = screen.getByRole("switch", { name: "Internal dealing (USA)" });
    expect(insider).not.toBeDisabled();
    await userEvent.click(insider);
    const dialog = screen.getByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Accendi" }));
    expect(hooks.mutate.mock.calls[0][0]).toEqual({ internal_dealing: true });
  });

  it("hides the five pieces of information on an older backend", () => {
    hooks.useGpu.mockReturnValue({ data: status({
      interruttori: { modello: true, classificazione: false, sentinella: false, recupero: false },
    }), isLoading: false });
    show();
    expect(screen.queryByRole("switch", { name: "Banche centrali" })).not.toBeInTheDocument();
    expect(screen.queryByRole("switch", { name: "Internal dealing (USA)" })).not.toBeInTheDocument();
  });

  it("hides the evening grave news switch on an older backend", () => {
    hooks.useGpu.mockReturnValue({ data: status({
      interruttori: { modello: true, classificazione: false, sentinella: false, recupero: false },
    }), isLoading: false });
    show();
    expect(screen.queryByRole("switch", { name: "Notizie gravi della sera" })).not.toBeInTheDocument();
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

  it("tells which case each sentinel alert was about", () => {
    const watched: GpuNotizia = { ...NEWS, id: 8, simbolo: "NVDA", titolo: "Nvidia downgraded", avviso: "in_riepilogo", avviso_per: "osservazione" };
    const quiet: GpuNotizia = { ...NEWS, id: 9, simbolo: "AMD", titolo: "AMD downgraded", avviso: null, avviso_per: null };
    hooks.useGpu.mockReturnValue({ data: status({
      sentinella: { cieca: "attiva", da: null, avvisi_oggi: 1, ultime_gravi: [NEWS, watched, quiet] },
    }), isLoading: false });
    hooks.useGpuNews.mockReturnValue({ data: { items: [], prossimo: null }, isLoading: false });
    show();
    const lines = screen.getAllByRole("listitem");
    expect(within(lines[0]).getByText("avviso · portafoglio")).toBeInTheDocument();
    expect(within(lines[1]).getByText("in riepilogo · osservazione")).toBeInTheDocument();
    expect(within(lines[2]).queryByText(/portafoglio|osservazione/)).not.toBeInTheDocument();
  });

  it("shows the ripasso switch (off), its counts, and the riassunto with the titles involved", () => {
    const rich: GpuNotizia = {
      ...NEWS, id: 10, simbolo: "NVDA", titolo: "Nvidia wins Microsoft order", riassunto: "Commessa Microsoft a Nvidia, persa da AMD.",
      titoli: [{ simbolo: "NVDA", ruolo: "principale", direzione: "positiva" }, { simbolo: "AMD", ruolo: "concorrente", direzione: "negativa" }],
      n_fonti: 3, fatto_id: 4, avviso: "inviato", avviso_per: "indiretto",
    };
    hooks.useGpu.mockReturnValue({ data: status({
      interruttori: { modello: true, classificazione: true, sentinella: true, recupero: true, ripasso: false },
      ripasso: { da_fare: 5161, rilette: 0, finestra: "00:30–06:30",
        ultima_notte: { notte: "2026-12-11", classificate: 900, errori: 2, finito: false } },
      sentinella: { cieca: "attiva", da: null, avvisi_oggi: 1, ultime_gravi: [rich] },
    }), isLoading: false });
    hooks.useGpuNews.mockReturnValue({ data: { items: [], prossimo: null }, isLoading: false });
    show();
    const sw = screen.getByRole("switch", { name: "Ripasso dell'archivio" });
    expect(sw).not.toBeChecked();
    expect(screen.getByTestId("gpu-ripasso")).toHaveTextContent("5.161 da rileggere, 0 rilette");
    expect(screen.getByText("Commessa Microsoft a Nvidia, persa da AMD.")).toBeInTheDocument();
    expect(screen.getByText("AMD concorrente ↓")).toBeInTheDocument();
    expect(screen.getByText("3 fonti")).toBeInTheDocument();
    expect(screen.getByText("avviso · indiretto")).toBeInTheDocument();
  });

  it("filters the classified news", async () => {
    hooks.useGpu.mockReturnValue({ data: status(), isLoading: false });
    show();
    await userEvent.selectOptions(screen.getByLabelText("Tipo"), "giudizio_analisti");
    expect(hooks.useGpuNews).toHaveBeenLastCalledWith(expect.objectContaining({ tipo: "giudizio_analisti" }));
    await userEvent.selectOptions(screen.getByLabelText("Importanza"), "3");
    await userEvent.type(screen.getByLabelText("Cerca nel titolo"), "Barclays");
    // revisione 15/12 (2·M5): one search when the typing stops, never one per key
    await waitFor(() => expect(hooks.useGpuNews).toHaveBeenLastCalledWith(
      expect.objectContaining({ tipo: "giudizio_analisti", importanza: "3", q: "Barclays" })));
    expect(hooks.useGpuNews).not.toHaveBeenCalledWith(expect.objectContaining({ q: "B" }));
  });

  it("a failed read of the news is said, not «Nessuna notizia classificata» (revisione 15/12 2·M5)", () => {
    hooks.useGpu.mockReturnValue({ data: status(), isLoading: false });
    hooks.useGpuNews.mockReturnValue({ data: undefined, isLoading: false, isError: true });
    show();
    expect(screen.getByText(/Impossibile leggere le notizie classificate/)).toBeInTheDocument();
    expect(screen.queryByText("Nessuna notizia classificata.")).toBeNull();
  });
});

