import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { GpuStatus } from "@/api/hooks/gpu";
import type { PodcastEpisode } from "@/api/hooks/podcast";
import { PodcastCard } from "./PodcastCard";

const hooks = vi.hoisted(() => ({
  admin: true, save: vi.fn(), gen: vi.fn(), state: vi.fn(), eps: vi.fn(),
}));
vi.mock("@/api/hooks/auth", () => ({ useIsAdmin: () => hooks.admin }));
vi.mock("@/api/hooks/gpu", async (orig) => ({
  ...(await orig<typeof import("@/api/hooks/gpu")>()),
  useSaveGpuSwitches: () => ({ mutate: hooks.save, isPending: false, error: null }),
}));
vi.mock("@/api/hooks/podcast", async (orig) => ({
  ...(await orig<typeof import("@/api/hooks/podcast")>()),
  usePodcast: hooks.state,
  usePodcastEpisodes: hooks.eps,
  useGeneratePodcast: () => ({ mutate: hooks.gen, isPending: false }),
}));

const EP: PodcastEpisode = {
  id: 3, edizione: "usa", giorno: "2026-12-09", stato: "inviato", titolo: "SMTrading · Wall Street · 09/12",
  sommario: "🇺🇸 …", copione: [{ tipo: "apertura", testo: "Benvenuti a SMTrading Wall Street" }],
  narrazione: { parti: ["notizie"], mancanti: [] }, durata_s: 245.2, segmenti_s: null, audio_bytes: 3000000,
  errore: null, origine: "programma", created_at: "2026-12-09T21:31:00Z",
};

function gpu(over: Partial<GpuStatus["interruttori"]> = {}): GpuStatus {
  return { interruttori: { modello: false, classificazione: false, sentinella: false, recupero: false, ...over } } as GpuStatus;
}

beforeEach(() => {
  hooks.admin = true;
  hooks.save.mockReset();
  hooks.gen.mockReset();
  hooks.state.mockReturnValue({
    data: {
      edizioni: [{ codice: "ita", nome: "Europa", bandiera: "🇪🇺", ora: "18:00", limite: "20:00" },
        { codice: "usa", nome: "Wall Street", bandiera: "🇺🇸", ora: "22:30", limite: "22:55" }],
      voce: { raggiungibile: true, motore: "kokoro", voce: "if_sara" }, in_corso: null,
    },
  });
  hooks.eps.mockReturnValue({ data: { items: [EP], in_corso: null }, isLoading: false });
});

describe("PodcastCard", () => {
  it("shows switches on by default (also with the model off), editions, voice and the episodes with a player", async () => {
    render(<PodcastCard s={gpu()} />);
    expect(screen.getByRole("switch", { name: "Podcast" })).toBeChecked();
    expect(screen.getByRole("switch", { name: "🇺🇸 Wall Street (22:30)" })).not.toBeDisabled();
    expect(screen.getByRole("switch", { name: "🇪🇺 Europa (18:00)" })).toBeChecked();
    expect(screen.getByTestId("podcast-voce")).toHaveTextContent("if_sara (kokoro)");
    const ep = screen.getByTestId("podcast-ep-3");
    expect(within(ep).getByText("inviato su Telegram")).toBeInTheDocument();
    expect(within(ep).getByText(/4:05/)).toBeInTheDocument();
    expect(ep.querySelector("audio")?.getAttribute("src")).toBe("/api/podcast/episodi/3/audio");
    await userEvent.click(within(ep).getByText("Mostra il copione"));
    expect(within(ep).getByText(/Benvenuti a SMTrading Wall Street/)).toBeInTheDocument();
  });

  it("edition switches wait for the podcast one; switching asks first and sends only that switch", async () => {
    render(<PodcastCard s={gpu({ podcast: true, podcast_usa: true })} />);
    await userEvent.click(screen.getByRole("switch", { name: "🇺🇸 Wall Street (22:30)" }));
    await userEvent.click(screen.getByRole("button", { name: "Spegni" }));
    expect(hooks.save).toHaveBeenCalledWith({ podcast_usa: false }, expect.anything());
  });

  it("voice B (VoxCPM2 on the card): off by default, shown only by a backend that has it, asks first", async () => {
    const { unmount } = render(<PodcastCard s={gpu()} />);
    expect(screen.queryByRole("switch", { name: /Voce B/ })).not.toBeInTheDocument();
    unmount();
    render(<PodcastCard s={gpu({ podcast_voce_b: false })} />);
    const b = screen.getByRole("switch", { name: /Voce B/ });
    expect(b).not.toBeChecked();
    await userEvent.click(b);
    await userEvent.click(screen.getByRole("button", { name: "Accendi" }));
    expect(hooks.save).toHaveBeenCalledWith({ podcast_voce_b: true }, expect.anything());
  });

  it("disables the editions when the podcast is off", () => {
    render(<PodcastCard s={gpu({ podcast: false })} />);
    expect(screen.getByRole("switch", { name: "🇺🇸 Wall Street (22:30)" })).toBeDisabled();
  });

  it("admin: test generation without Telegram, and generate-and-send after a confirmation", async () => {
    render(<PodcastCard s={gpu()} />);
    await userEvent.click(screen.getByRole("button", { name: "🇺🇸 Genera ora (prova)" }));
    expect(hooks.gen).toHaveBeenCalledWith({ edizione: "usa", invia: false }, expect.anything());
    await userEvent.click(screen.getByRole("button", { name: "🇪🇺 Genera e invia" }));
    expect(hooks.gen).toHaveBeenCalledTimes(1);
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Genera e invia" }));
    expect(hooks.gen).toHaveBeenLastCalledWith({ edizione: "ita", invia: true }, expect.anything());
  });

  it("viewer: read only", () => {
    hooks.admin = false;
    render(<PodcastCard s={gpu()} />);
    expect(screen.getByRole("switch", { name: "Podcast" })).toBeDisabled();
    expect(screen.queryByRole("button", { name: /Genera/ })).not.toBeInTheDocument();
    expect(screen.getByTestId("podcast-ep-3").querySelector("audio")).not.toBeNull();
  });

  it("while an episode is being prepared the buttons wait", () => {
    hooks.state.mockReturnValue({ data: { edizioni: [{ codice: "usa", nome: "Wall Street", bandiera: "🇺🇸", ora: "22:30",
      limite: "22:55" }], voce: { raggiungibile: false, motore: null, voce: null }, in_corso: "usa" } });
    render(<PodcastCard s={gpu()} />);
    expect(screen.getByRole("button", { name: "🇺🇸 Genera ora (prova)" })).toBeDisabled();
    expect(screen.getByTestId("podcast-in-corso")).toBeInTheDocument();
    expect(screen.getByTestId("podcast-voce")).toHaveTextContent("non raggiungibile");
  });

  it("a failed read of the episodes is said (revisione 15/12 2·M5)", () => {
    hooks.eps.mockReturnValue({ data: undefined, isLoading: false, isError: true });
    render(<PodcastCard s={gpu()} />);
    expect(screen.getByText(/Impossibile leggere gli episodi/)).toBeInTheDocument();
  });
});

