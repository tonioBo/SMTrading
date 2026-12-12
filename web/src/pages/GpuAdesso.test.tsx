import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, renderHook, screen, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { GpuAdesso as Adesso } from "@/api/hooks/gpu";
import { countdown, GpuAdesso } from "./GpuAdesso";

const hooks = vi.hoisted(() => ({ useGpuAdesso: vi.fn(), apiFetch: vi.fn() }));
vi.mock("@/api/client", async (orig) => ({
  ...(await orig<typeof import("@/api/client")>()),
  apiFetch: hooks.apiFetch,
}));

const NOW = new Date("2026-12-09T21:40:00Z"); // 22:40 Rome

function adesso(over: Partial<Adesso> = {}): Adesso {
  return {
    ora: NOW.toISOString(),
    lavori: [],
    prossimo: {
      giro_at: "2026-12-09T21:47:30Z",
      recupero_at: "2026-12-09T23:30:00Z",
      podcast: { edizione: "ita", nome: "Europa", bandiera: "🇪🇺", at: "2026-12-10T17:00:00Z" },
    },
    modello: { stato: "dormiente", controllato_at: "2026-12-09T21:39:30Z", ultima_risposta: "2026-12-09T21:32:00Z",
      occupato: false, richieste_in_corso: 0,
      irraggiungibile_da: null, secondi_medi: 3.2 },
    stanotte: { finestra: "00:30–06:30", dalle: "2026-12-09T23:30:00Z", alle: "2026-12-10T05:30:00Z", in_corso: false,
      acceso: true, fatte: 1000, da_fare: 3000, totale: 4000, classificate: 0, errori: 0, per_minuto: 15, misurato: false,
      fine_stimata: null, notti: 1, avvisi_oggi: 2 },
    ultima_ora: { classificate: 42, errori: 1 },
    ultime: [
      { id: 2, titolo: "Tesla, Barclays taglia il giudizio", simbolo: "TSLA", tipo: "giudizio_analisti", esito: "ok",
        grave: true, classificata: "2026-12-09T21:32:00Z" },
      { id: 1, titolo: "Mercati in calo", simbolo: null, tipo: "macro", esito: "ok", grave: false,
        classificata: "2026-12-09T21:31:00Z" },
    ],
    ...over,
  };
}

async function show(a: Adesso) {
  const mod = await import("@/api/hooks/gpu");
  vi.spyOn(mod, "useGpuAdesso").mockReturnValue({ data: a, isLoading: false, error: null } as never);
  render(<GpuAdesso />);
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(NOW);
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("Adesso", () => {
  it("idle: waiting, with the next round, the backfill and the podcast", async () => {
    await show(adesso());
    expect(screen.getByTestId("adesso-attesa")).toHaveTextContent("in attesa");
    const next = screen.getByTestId("adesso-prossimi");
    expect(next).toHaveTextContent("Prossimo giro: tra 7:30");
    expect(next).toHaveTextContent("Recupero notturno: dalle 10/12 00:30 (tra 1:50:00)");
    expect(next).toHaveTextContent("🇪🇺 Europa alle 10/12 18:00");
    expect(screen.getByTestId("adesso-modello")).toHaveTextContent("a riposo");
    expect(screen.getByTestId("adesso-archivio")).toHaveTextContent("1.000 di 4.000 (25%) · rimangono 3.000");
    expect(screen.getByTestId("adesso-fine")).toHaveTextContent("ancora circa 1 notti");
    expect(screen.getByTestId("adesso-ultima-ora")).toHaveTextContent("42 classificate");
    const feed = within(screen.getByTestId("adesso-feed")).getAllByRole("listitem");
    expect(feed[0]).toHaveTextContent("TSLA");
    expect(within(feed[0]).getByText("grave")).toBeInTheDocument();
    expect(within(feed[1]).getByText("non grave")).toBeInTheDocument();
  });

  it("the regista's panel when the backend sends it", async () => {
    await show(adesso({ regista: { attivo: true, banco: null, modello: "qwen3-14b", caricato_dal: null,
      ultima_attivita: null, in_corso: [], in_coda: [], per_lavoro: {}, cambi: [], cambi_oggi: 2 } }));
    expect(screen.getByTestId("regista-cambi-oggi")).toHaveTextContent("2");
  });

  it("a classification round in progress", async () => {
    await show(adesso({ lavori: [{ lavoro: "giro", iniziato_at: "2026-12-09T21:38:00Z", aggiornato_at: null,
      fatti: 5, totale: 12, fase: null, edizione: null }] }));
    expect(screen.queryByTestId("adesso-attesa")).not.toBeInTheDocument();
    expect(screen.getByTestId("adesso-giro")).toHaveTextContent("5 di 12 · dalle 22:38");
    const bar = within(screen.getByTestId("adesso-giro")).getByRole("progressbar");
    expect(bar).toHaveAttribute("aria-valuenow", "5");
  });

  it("the nightly backfill: a batch, tonight's numbers and the estimated end", async () => {
    vi.setSystemTime(new Date("2026-12-10T01:00:00Z"));
    await show(adesso({
      lavori: [{ lavoro: "recupero", iniziato_at: "2026-12-10T00:59:50Z", aggiornato_at: null, fatti: 7, totale: 15,
        fase: null, edizione: null }],
      prossimo: { giro_at: "2026-12-10T01:05:00Z", recupero_at: null, podcast: null },
      stanotte: { ...adesso().stanotte, in_corso: true, classificate: 1350, errori: 3, per_minuto: 14.8, misurato: true,
        fine_stimata: "2026-12-10T04:20:00Z", notti: 1 },
    }));
    expect(screen.getByTestId("adesso-recupero")).toHaveTextContent("7 di 15");
    expect(screen.getByTestId("adesso-prossimi")).toHaveTextContent("in corso fino alle 06:30");
    expect(screen.getByTestId("adesso-notte")).toHaveTextContent("1.350 classificate, 3 errori");
    expect(screen.getByTestId("adesso-stanotte")).toHaveTextContent("14,8 al minuto (misurato stanotte)");
    expect(screen.getByTestId("adesso-fine")).toHaveTextContent("verso le 05:20");
  });

  it("the ripasso: a batch with the archive left, and tonight's re-read news", async () => {
    vi.setSystemTime(new Date("2026-12-10T03:00:00Z"));
    await show(adesso({
      lavori: [{ lavoro: "ripasso", iniziato_at: "2026-12-10T02:59:50Z", aggiornato_at: null, fatti: 4, totale: 4800,
        fase: null, edizione: null }],
      stanotte: { ...adesso().stanotte, in_corso: true,
        ripasso: { acceso: true, da_fare: 4800, rilette: 361, errori: 1 } },
    }));
    expect(screen.getByTestId("adesso-ripasso")).toHaveTextContent("Ripasso dell'archivio con il modello nuovo");
    expect(screen.getByTestId("adesso-ripasso")).toHaveTextContent("4 di 4.800");
    expect(screen.getByTestId("adesso-ripasso-notte")).toHaveTextContent("361 rilette, 1 errori · rimangono 4.800");
  });

  it("a podcast episode and its phase", async () => {
    await show(adesso({ lavori: [{ lavoro: "podcast", iniziato_at: "2026-12-09T21:30:00Z", aggiornato_at: null,
      fatti: 0, totale: null, fase: "voce", edizione: "usa" }] }));
    const p = screen.getByTestId("adesso-podcast");
    expect(p).toHaveTextContent("🇺🇸 Wall Street in preparazione");
    expect(within(p).getByText("▶ voce e mix")).toBeInTheDocument();
    expect(within(p).getByText("testo")).toBeInTheDocument();
  });

  it("the European edition in progress (code «ita»)", async () => {
    await show(adesso({ lavori: [{ lavoro: "podcast", iniziato_at: "2026-12-10T17:00:00Z", aggiornato_at: null,
      fatti: 0, totale: null, fase: "voce", edizione: "ita" }] }));
    expect(screen.getByTestId("adesso-podcast")).toHaveTextContent("🇪🇺 Europa in preparazione");
    expect(screen.getByTestId("adesso-podcast")).not.toHaveTextContent("Borsa Italiana");
  });

  it("the model busy outside the planned work (a test script, a manual request)", async () => {
    await show(adesso({ modello: { ...adesso().modello, stato: "caricato", occupato: true, richieste_in_corso: 2 } }));
    expect(screen.queryByTestId("adesso-attesa")).not.toBeInTheDocument();
    const busy = screen.getByTestId("adesso-occupato");
    expect(busy).toHaveTextContent("Il modello sta lavorando — richiesta fuori dai lavori pianificati (prove o richieste manuali)");
    expect(busy).toHaveTextContent("2 richieste in corso");
    expect(screen.getByRole("status", { name: "modello al lavoro" })).toBeInTheDocument();
  });

  it("a planned job running while the model is busy: the job, not the outside notice", async () => {
    await show(adesso({
      lavori: [{ lavoro: "giro", iniziato_at: "2026-12-09T21:40:00Z", aggiornato_at: "2026-12-09T21:40:10Z", fatti: 1, totale: 4, fase: null, edizione: null }],
      modello: { ...adesso().modello, stato: "caricato", occupato: true, richieste_in_corso: 1 },
    }));
    expect(screen.getByTestId("adesso-giro")).toBeInTheDocument();
    expect(screen.queryByTestId("adesso-occupato")).not.toBeInTheDocument();
  });

  it("busy unknown: still «in attesa»", async () => {
    await show(adesso({ modello: { ...adesso().modello, occupato: null, richieste_in_corso: null } }));
    expect(screen.getByTestId("adesso-attesa")).toHaveTextContent("in attesa");
  });

  it("an unreachable model", async () => {
    await show(adesso({ modello: { ...adesso().modello, stato: "irraggiungibile", irraggiungibile_da: "2026-12-09T21:00:00Z" } }));
    expect(screen.getByTestId("adesso-modello")).toHaveTextContent("non raggiungibile dalle 22:00");
    expect(screen.getByTestId("adesso-prossimi")).toHaveTextContent("quando il modello risponde");
  });

  it("countdown", () => {
    expect(countdown("2026-12-09T21:41:05Z", NOW)).toBe("1:05");
    expect(countdown("2026-12-09T23:30:00Z", NOW)).toBe("1:50:00");
    expect(countdown("2026-12-09T21:39:00Z", NOW)).toBeNull();
  });
});

describe("useGpuAdesso polling", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("polls every 10 s while visible and pauses while the tab is hidden", async () => {
    vi.useRealTimers(); // the Date-only fake of the render tests, then every timer
    vi.useFakeTimers();
    hooks.apiFetch.mockReset();
    hooks.apiFetch.mockResolvedValue(adesso());
    const { useGpuAdesso, ADESSO_POLL_MS } = await import("@/api/hooks/gpu");
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
    renderHook(() => useGpuAdesso(), { wrapper });
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(hooks.apiFetch).toHaveBeenCalledTimes(1);
    expect(hooks.apiFetch).toHaveBeenCalledWith("/api/elaborazioni-gpu/adesso");
    await act(async () => { await vi.advanceTimersByTimeAsync(ADESSO_POLL_MS); });
    expect(hooks.apiFetch).toHaveBeenCalledTimes(2);
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    try {
      await act(async () => { await vi.advanceTimersByTimeAsync(ADESSO_POLL_MS * 5); });
      expect(hooks.apiFetch.mock.calls.length).toBeLessThanOrEqual(3); // at most the one already scheduled
      const paused = hooks.apiFetch.mock.calls.length;
      await act(async () => { await vi.advanceTimersByTimeAsync(ADESSO_POLL_MS * 5); });
      expect(hooks.apiFetch).toHaveBeenCalledTimes(paused);
    } finally {
      visibility.mockRestore();
    }
    qc.clear();
  });
});
