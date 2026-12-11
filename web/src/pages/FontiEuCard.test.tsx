import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { FontiEu } from "@/api/hooks/gpu";
import { FontiEuCard } from "./FontiEuCard";

const hooks = vi.hoisted(() => ({ admin: true, save: vi.fn(), data: undefined as unknown }));
vi.mock("@/api/hooks/auth", () => ({ useIsAdmin: () => hooks.admin }));
vi.mock("@/api/hooks/gpu", async (orig) => ({
  ...(await orig<typeof import("@/api/hooks/gpu")>()),
  useFontiEu: () => ({ data: hooks.data }),
  useSaveFontiEu: () => ({ mutate: hooks.save, isPending: false }),
}));

const DATA: FontiEu = {
  acceso: false, modello: null, raccolta: { at: null, ogni_minuti: 15 }, traduzione: null, in_coda: 0, oggi: 0,
  fonti: [
    { codice: "bce_comunicati", nome: "BCE — comunicati", url: "https://www.ecb.europa.eu/rss/press.html",
      lingua: "en", paese: "EU", termini: "Uso libero citando la BCE.", esito_termini: "consentita", simbolo: null,
      acceso: false, ultima: null },
    { codice: "ansa_economia", nome: "ANSA Economia", url: "https://www.ansa.it/x.xml", lingua: "it", paese: "IT",
      termini: "Solo uso personale in un lettore RSS.", esito_termini: "dubbia", simbolo: null, acceso: false,
      ultima: { voci: 0, nuove: 0, errore: "HTTP 404" } },
  ],
};

beforeEach(() => {
  hooks.admin = true;
  hooks.save.mockReset();
  hooks.data = DATA;
});

describe("FontiEuCard", () => {
  it("everything off, the terms outcome per source, no model", () => {
    render(<FontiEuCard />);
    expect(screen.getByText("Fonti europee: spento")).toBeInTheDocument();
    expect(within(screen.getByTestId("fonte-bce_comunicati")).getByText("termini: consentita")).toBeInTheDocument();
    expect(within(screen.getByTestId("fonte-ansa_economia")).getByText("termini: da decidere")).toBeInTheDocument();
    expect(screen.getByText(/ultima lettura: HTTP 404/)).toBeInTheDocument();
    expect(screen.getByTestId("fonti-eu-traduzione")).toHaveTextContent("nessun modello scelto (spenta)");
  });

  it("an admin switches the use and one source", async () => {
    render(<FontiEuCard />);
    await userEvent.click(screen.getByRole("switch", { name: "Fonti europee" }));
    expect(hooks.save.mock.calls[0][0]).toEqual({ fonti_eu: true });
    await userEvent.click(screen.getByRole("switch", { name: "BCE — comunicati" }));
    expect(hooks.save.mock.calls[1][0]).toEqual({ fonti: { bce_comunicati: true } });
  });

  it("a viewer cannot switch", () => {
    hooks.admin = false;
    render(<FontiEuCard />);
    expect(screen.getByRole("switch", { name: "Fonti europee" })).toBeDisabled();
  });
});
