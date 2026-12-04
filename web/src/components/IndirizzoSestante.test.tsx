import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it } from "vitest";
import { previewUrls, validaIndirizzo, type IndirizzoSetting, type IndirizzoValori } from "@/api/hooks/neurographIndirizzo";
import { createQueryClient } from "@/queryClient";
import { IndirizzoSestante } from "./IndirizzoSestante";

const DEF: IndirizzoValori = {
  schema: "http", host: "192.168.4.4", porta: 18088,
  percorso_serie: "/api/serie", percorso_dati: "/api/dati/smtrading",
  percorso_posta: "/api/smtrading/posta.md", percorso_guida: "/api/smtrading/guida.md",
  timeout_strumenti_s: 20, timeout_posta_s: 10, strumenti_on: true, invio_on: true, posta_on: true,
};
const SETTING: IndirizzoSetting = {
  origine: "server",
  valori: { ...DEF, host: "10.0.0.7" },
  predefiniti: DEF,
  url: previewUrls({ ...DEF, host: "10.0.0.7" }),
  attivi: previewUrls({ ...DEF, host: "10.0.0.7" }),
  chiave_impostata: true,
  nota_chiave: "La chiave dell'invio notturno non si cambia da qui e non si mostra: è nella configurazione del server.",
};

let status = 200;
let saved: unknown = null;
let tested: unknown = null;
const server = setupServer(
  http.get("*/api/neurograph-indirizzo", () =>
    status === 200 ? HttpResponse.json(SETTING) : HttpResponse.json({ code: "FORBIDDEN", message: "x" }, { status })),
  http.put("*/api/neurograph-indirizzo", async ({ request }) => {
    saved = await request.json();
    return HttpResponse.json({ ...SETTING, origine: "portale", valori: saved });
  }),
  http.post("*/api/neurograph-indirizzo/prova", async ({ request }) => {
    tested = await request.json();
    const u = previewUrls(tested as IndirizzoValori);
    return HttpResponse.json({ risultati: [
      { uso: "serie", nome: "Strumenti degli agenti", url: u.serie, ok: true, esito: "risponde (HTTP 405)" },
      { uso: "dati", nome: "Invio notturno", url: u.dati, ok: true, esito: "risponde (HTTP 405)" },
      { uso: "posta", nome: "Posta", url: u.posta, ok: false, esito: "nessuna risposta (ConnectTimeout)" },
      { uso: "guida", nome: "Guida", url: u.guida, ok: true, esito: "risponde (HTTP 200)" },
    ] });
  }),
);
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => {
  server.resetHandlers();
  status = 200;
  saved = null;
  tested = null;
});
afterAll(() => server.close());

function mount() {
  const qc = createQueryClient();
  qc.setDefaultOptions({ queries: { retry: false } });
  return render(
    <QueryClientProvider client={qc}>
      <IndirizzoSestante />
    </QueryClientProvider>,
  );
}

const preview = () => screen.getByTestId("indirizzo-anteprima");

describe("previewUrls / validaIndirizzo", () => {
  it("derives every URL from every field", () => {
    expect(previewUrls({ ...DEF, schema: "https", host: "sestante.lan", porta: 8443, percorso_serie: "/v2" })).toEqual({
      serie: "https://sestante.lan:8443/v2",
      dati: "https://sestante.lan:8443/api/dati/smtrading",
      posta: "https://sestante.lan:8443/api/smtrading/posta.md",
      guida: "https://sestante.lan:8443/api/smtrading/guida.md",
    });
    expect(previewUrls({ ...DEF, host: "fd00::4" }).serie).toBe("http://[fd00::4]:18088/api/serie");
  });

  it("checks each field", () => {
    expect(validaIndirizzo(DEF)).toEqual({});
    expect(validaIndirizzo({ ...DEF, host: "" }).host).toBeTruthy();
    expect(validaIndirizzo({ ...DEF, host: "user:pw@10.0.0.1" }).host).toBeTruthy();
    expect(validaIndirizzo({ ...DEF, host: "300.1.1.1" }).host).toBeTruthy();
    expect(validaIndirizzo({ ...DEF, host: "sestante.lan" }).host).toBeUndefined();
    expect(validaIndirizzo({ ...DEF, porta: 0 }).porta).toBeTruthy();
    expect(validaIndirizzo({ ...DEF, porta: 65536 }).porta).toBeTruthy();
    expect(validaIndirizzo({ ...DEF, porta: Number.NaN }).porta).toBeTruthy();
    expect(validaIndirizzo({ ...DEF, percorso_serie: "api" }).percorso_serie).toBe("Deve iniziare con «/»");
    expect(validaIndirizzo({ ...DEF, percorso_dati: "//evil/x" }).percorso_dati).toBeTruthy();
    expect(validaIndirizzo({ ...DEF, percorso_posta: "/a/../b" }).percorso_posta).toBeTruthy();
    expect(validaIndirizzo({ ...DEF, percorso_guida: "/g.md?x=1" }).percorso_guida).toBeTruthy();
    expect(validaIndirizzo({ ...DEF, timeout_strumenti_s: 0 }).timeout_strumenti_s).toBeTruthy();
    expect(validaIndirizzo({ ...DEF, timeout_posta_s: 61 }).timeout_posta_s).toBeTruthy();
  });
});

describe("IndirizzoSestante", () => {
  it("shows the values in force with the full URLs, never the key", async () => {
    mount();
    expect(await screen.findByLabelText("Host")).toHaveValue("10.0.0.7");
    expect(within(preview()).getByText("http://10.0.0.7:18088/api/serie")).toBeInTheDocument();
    expect(screen.getByText(/configurazione del server: niente cambia finché non si salva/)).toBeInTheDocument();
    expect(screen.getByText(/La chiave è impostata/)).toBeInTheDocument();
    expect(screen.getByText(/nella configurazione del server/)).toBeInTheDocument();
  });

  it("previews as you type, refuses a wrong field, restores the defaults and saves", async () => {
    const user = userEvent.setup();
    mount();
    const host = await screen.findByLabelText("Host");
    await user.clear(host);
    await user.type(host, "10.9.9.9");
    const porta = screen.getByLabelText("Porta");
    await user.clear(porta);
    await user.type(porta, "70000");
    expect(screen.getByText("Da 1 a 65535")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Salva" })).toBeDisabled();
    await user.clear(porta);
    await user.type(porta, "9000");
    expect(within(preview()).getByText("http://10.9.9.9:9000/api/smtrading/posta.md")).toBeInTheDocument();
    await user.click(screen.getByRole("switch", { name: "Posta e guida" }));
    expect(within(preview()).getAllByText("(spento)")).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: "Ripristina valori predefiniti" }));
    expect(screen.getByLabelText("Host")).toHaveValue("192.168.4.4");
    expect(within(preview()).getByText("http://192.168.4.4:18088/api/dati/smtrading")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Salva" }));
    await screen.findByText(/Ora si usano i valori salvati qui/);
    expect(saved).toEqual(DEF);
  });

  it("tests the form's URLs and shows each outcome", async () => {
    const user = userEvent.setup();
    mount();
    await screen.findByLabelText("Host");
    await user.click(screen.getByRole("button", { name: "Prova collegamento" }));
    expect(await within(preview()).findByText("nessuna risposta (ConnectTimeout)")).toBeInTheDocument();
    expect(within(preview()).getAllByText("risponde (HTTP 405)")).toHaveLength(2);
    expect((tested as IndirizzoValori).host).toBe("10.0.0.7");
  });

  it("shows nothing to a viewer", async () => {
    status = 403;
    const { container } = mount();
    await new Promise((r) => setTimeout(r, 50));
    expect(container).toBeEmptyDOMElement();
  });
});
