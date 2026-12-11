import { render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { GpuRegista } from "@/api/hooks/gpu";
import { Regista } from "./GpuRegista";

const NOW = new Date("2026-12-12T09:00:00Z"); // 10:00 Rome

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(NOW);
});

afterEach(() => {
  vi.useRealTimers();
});

const base: GpuRegista = {
  attivo: true,
  banco: null,
  modello: "qwen3-4b-instruct-2507",
  caricato_dal: "2026-12-12T08:55:00Z",
  ultima_attivita: "2026-12-12T08:59:58Z",
  in_corso: [{ lavoro: "classificazione", etichetta: "giro delle notizie", classe: "notizie gravi",
    modello: "qwen3-4b-instruct-2507", da_s: 3.2 }],
  in_coda: [{ lavoro: "podcast", etichetta: "podcast", classe: "riassunti, podcast, ripasso", modello: "qwen3-14b",
    attesa_s: 41 }],
  per_lavoro: { podcast: 1 },
  cambi: [{ at: "2026-12-12T08:55:00Z", da: "qwen3-14b", a: "qwen3-4b-instruct-2507", perche: "priorità",
    lavoro: "classificazione" }],
  cambi_oggi: 3,
};

describe("Regista", () => {
  it("the model on the card, what runs, what waits and the switches of the day", () => {
    render(<Regista r={base} />);
    expect(screen.getByTestId("regista-modello")).toHaveTextContent("qwen3-4b-instruct-2507 dalle 09:55");
    expect(screen.getByTestId("regista-in-corso")).toHaveTextContent("giro delle notizie · qwen3-4b-instruct-2507 · da 3 s");
    const coda = within(screen.getByTestId("regista-in-coda")).getAllByRole("listitem");
    expect(coda[0]).toHaveTextContent("podcast (riassunti, podcast, ripasso) · qwen3-14b · in attesa da 41 s");
    expect(screen.getByTestId("regista-cambi-oggi")).toHaveTextContent("3");
    expect(screen.getByTestId("regista-cambi")).toHaveTextContent(
      "09:55 qwen3-14b → qwen3-4b-instruct-2507 · priorità (classificazione)");
    expect(screen.queryByTestId("regista-banco")).not.toBeInTheDocument();
  });

  it("the bench holding the card, an empty queue, minutes for long waits", () => {
    render(<Regista r={{ ...base, banco: { chi: "modelli-valuta", dal: "2026-12-12T08:30:00Z" }, in_corso: [],
      in_coda: [{ ...base.in_coda![0], attesa_s: 125 }], cambi: [], cambi_oggi: 0 }} />);
    expect(screen.getByTestId("regista-banco")).toHaveTextContent("Banco di prova in corso (modelli-valuta, dalle 09:30)");
    expect(screen.getByTestId("regista-in-corso")).toHaveTextContent("nessuna richiesta");
    expect(screen.getByTestId("regista-in-coda")).toHaveTextContent("in attesa da 2 min 5 s");
    expect(screen.getByTestId("regista-cambi")).toHaveTextContent("nessun cambio");
  });

  it("without its Redis state: requests go straight", () => {
    render(<Regista r={{ attivo: false }} />);
    expect(screen.getByTestId("regista")).toHaveTextContent("Coda non leggibile");
  });
});
