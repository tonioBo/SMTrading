import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ResocontiMensili, ResocontoMensile } from "@/api/hooks/resoconti";
import { ResocontiMensiliCard } from "./ResocontiMensiliCard";

const hooks = vi.hoisted(() => ({ admin: true, prepara: vi.fn(), list: vi.fn() }));
vi.mock("@/api/hooks/auth", () => ({ useIsAdmin: () => hooks.admin }));
vi.mock("@/api/hooks/resoconti", async (orig) => ({
  ...(await orig<typeof import("@/api/hooks/resoconti")>()),
  useResocontiMensili: hooks.list,
  usePreparaResoconto: () => ({ mutate: hooks.prepara, isPending: false }),
}));

const R: ResocontoMensile = {
  id: 4, mese: "2026-11", nome: "novembre 2026", parziale: false, fino_al: "2026-11-30", origine: "programma",
  sintesi: { risultato_eur: "73.55", risultato_pct: "0.87", operazioni_chiuse: 7 },
  commento: { fonte: "frasi fisse", esito: "nessun modello scelto" }, pdf_bytes: 40000, creato_at: "2026-12-01T06:30:00Z",
};
const P: ResocontoMensile = { ...R, id: 5, mese: "2026-12", nome: "dicembre 2026", parziale: true };

const show = (over: Partial<ResocontiMensili> = {}) => {
  hooks.list.mockReturnValue({
    data: { items: [P, R], in_corso: null, interruttore: false, modello: null, stato: {}, ...over }, isLoading: false, isError: false,
  });
  render(<ResocontiMensiliCard />);
};

beforeEach(() => {
  hooks.admin = true;
  hooks.prepara.mockReset();
});

describe("ResocontiMensiliCard", () => {
  it("lists the months with their numbers and the PDF to download; the running one is marked", () => {
    show();
    const row = screen.getByTestId("resoconto-4");
    expect(row).toHaveTextContent("Novembre 2026");
    expect(row).toHaveTextContent("73,55");
    expect(document.body).not.toHaveTextContent(/agenti|costo/i);
    expect(within(row).queryByText("parziale")).toBeNull();
    expect(within(row).getByRole("link", { name: "Scarica il resoconto di novembre 2026" }))
      .toHaveAttribute("href", "/api/resoconti-mensili/4/pdf");
    expect(within(screen.getByTestId("resoconto-5")).getByText("parziale")).toBeInTheDocument();
    expect(screen.getByText(/preparazione automatica è spenta/)).toBeInTheDocument();
  });

  it("an admin prepares last month or the running one", async () => {
    show({ items: [], interruttore: true });
    expect(screen.getByText("Nessun resoconto ancora pronto.")).toBeInTheDocument();
    expect(screen.getByText(/primo giorno del mese alle 7:30/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Prepara il mese in corso (parziale)" }));
    expect(hooks.prepara).toHaveBeenCalledWith("corrente", expect.anything());
    await userEvent.click(screen.getByRole("button", { name: "Prepara il mese scorso" }));
    expect(hooks.prepara).toHaveBeenLastCalledWith("scorso", expect.anything());
  });

  it("while one is prepared the buttons wait; a failure is told", () => {
    show({ in_corso: "2026-12", stato: { esito: "errore" } });
    expect(screen.getByRole("status")).toHaveTextContent("in preparazione");
    expect(screen.getByRole("button", { name: "Prepara il mese scorso" })).toBeDisabled();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("tells the last failure", () => {
    show({ stato: { esito: "errore", at: "2026-12-01T06:30:00Z" } });
    expect(screen.getByRole("alert")).toHaveTextContent("non è riuscita");
  });

  it("tells what an automatic report is waiting for, and what an incomplete one lacks", () => {
    show({ stato: { esito: "attesa", manca: ["l'indice VWCE"] },
      items: [{ ...R, sintesi: { ...R.sintesi, manca: ["la chiusura di SPY del 30/11/2026"] } }] });
    expect(screen.getByRole("status")).toHaveTextContent("in attesa di: l'indice VWCE");
    expect(screen.getByTestId("resoconto-4")).toHaveTextContent("mancano: la chiusura di SPY del 30/11/2026");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("says when the model chose the sentences", () => {
    show({ items: [{ ...R, commento: { fonte: "modello", esito: "ok" } }] });
    expect(screen.getByTestId("resoconto-4")).toHaveTextContent("frasi scelte dal modello");
  });

  it("a viewer downloads but does not prepare; nothing with an older backend", () => {
    hooks.admin = false;
    show();
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.getAllByRole("link")).toHaveLength(2);
    hooks.list.mockReturnValue({ data: undefined, isLoading: false, isError: true });
    const { container } = render(<ResocontiMensiliCard />);
    expect(container).toBeEmptyDOMElement();
  });
});
