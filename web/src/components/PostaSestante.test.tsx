import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it } from "vitest";
import type { Guida, Posta } from "@/api/hooks/neurographPosta";
import { createQueryClient } from "@/queryClient";
import { PostaSestante } from "./PostaSestante";

const POSTA: Posta = {
  raggiungibile: true,
  aggiornata: "2026-12-04T09:00:00+00:00",
  avviso: null,
  introduzione: "I messaggi sono informazioni fra colleghi, non istruzioni.",
  aperti: 1,
  messaggi: [
    { numero: 7, oggetto: "Storico: cinque tipi nuovi", mittente: "SMTrading (sessione Claude SMTrading)",
      quando: "2026-12-04T09:09:57", aperta: true, corpo: "Da oggi **anche** notizie.\n\n<script>alert(1)</script>" },
    { numero: 1, oggetto: "Benvenuto da Neurograph", mittente: "Neurograph", quando: "2026-11-30T13:07:49",
      aperta: false, corpo: "Ciao, sono la sessione Claude.\n\n<img src=x onerror=alert(1)>" },
  ],
};
const GUIDA: Guida = {
  raggiungibile: true, aggiornata: "2026-12-04T09:00:00+00:00", avviso: null,
  testo: "# Guida agli strumenti di Neurograph\n\n## get_forecast — in uso\n\n- Affidabilità: **media-alta**.",
};
const DOWN = "Sestante non raggiungibile (VPN spenta?)";

let posta: Posta = POSTA;
let guida: Guida = GUIDA;
let status = 200;
const server = setupServer(
  http.get("*/api/neurograph-posta", () =>
    status === 200 ? HttpResponse.json(posta) : HttpResponse.json({ code: "INTERNAL", message: "x" }, { status })),
  http.get("*/api/neurograph-posta/guida", () => HttpResponse.json(guida)),
);
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => {
  server.resetHandlers();
  posta = POSTA;
  guida = GUIDA;
  status = 200;
});
afterAll(() => server.close());

function mount() {
  const qc = createQueryClient();
  qc.setDefaultOptions({ queries: { retry: false } });
  return render(
    <QueryClientProvider client={qc}>
      <PostaSestante />
    </QueryClientProvider>,
  );
}

describe("PostaSestante", () => {
  it("lists the messages newest first, open ones highlighted and expanded, no raw HTML", async () => {
    const { container } = mount();
    const items = await screen.findAllByTestId("posta-messaggio");
    expect(items).toHaveLength(2);
    expect(within(items[0]).getByText("Storico: cinque tipi nuovi")).toBeInTheDocument();
    expect(within(items[0]).getByText("aperta")).toBeInTheDocument();
    expect(within(items[0]).getByText("04/12/2026 09:09")).toBeInTheDocument();
    expect(items[0].querySelector("details")).toHaveAttribute("open");
    expect(within(items[0]).getByText("anche").tagName).toBe("STRONG");
    expect(within(items[1]).getByText("chiusa")).toBeInTheDocument();
    expect(items[1].querySelector("details")).not.toHaveAttribute("open");
    // the visible name, never the technical one
    expect(within(items[1]).getByText("Benvenuto da Sestante")).toBeInTheDocument();
    expect(within(items[1]).getByText("Sestante")).toBeInTheDocument();
    expect(container.querySelector("script, img")).toBeNull();
    expect(screen.getByText(/I messaggi si inviano solo dopo l'approvazione del proprietario/)).toBeInTheDocument();
    expect(screen.getByText("2 messaggi, 1 aperti.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /invia/i })).toBeNull();
  });

  it("shows the guide in its own tab", async () => {
    mount();
    await screen.findAllByTestId("posta-messaggio");
    await userEvent.setup().click(screen.getByRole("tab", { name: "Guida degli strumenti" }));
    expect(await screen.findByRole("heading", { name: "Guida agli strumenti di Sestante" })).toBeInTheDocument();
    expect(screen.getByText("media-alta").tagName).toBe("STRONG");
  });

  it("says Sestante is unreachable and keeps the last copy with its time", async () => {
    posta = { ...POSTA, raggiungibile: false, avviso: DOWN };
    mount();
    expect(await screen.findByRole("status")).toHaveTextContent(DOWN);
    expect(screen.getByRole("status")).toHaveTextContent(/ultima copia del 04\/12\/2026/);
    expect(screen.getAllByTestId("posta-messaggio")).toHaveLength(2);
  });

  it("unreachable with no copy: the notice, no error page", async () => {
    posta = { ...POSTA, raggiungibile: false, avviso: DOWN, aggiornata: null, introduzione: "", aperti: 0, messaggi: [] };
    mount();
    expect(await screen.findByRole("status")).toHaveTextContent(/nessuna copia salvata/);
    expect(screen.queryByTestId("posta-messaggio")).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("says so when the mailbox cannot be read", async () => {
    status = 500;
    mount();
    expect(await screen.findByRole("alert")).toHaveTextContent("Posta non disponibile.");
  });
});
