import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import type { CashMovement, CashMovementsStatus } from "@/api/types";
import { renderApp } from "@/test/render";
import { commonHandlers } from "@/test/handlers";

vi.mock("@/lib/ws", async (orig) => ({
  ...(await orig<typeof import("@/lib/ws")>()),
  useLiveSocket: () => ({ socket: null, status: "open" }),
}));

const move = (id: number, over: Partial<CashMovement> = {}): CashMovement => ({
  id,
  link_id: "l1",
  link_name: "Alpaca reale",
  broker_id: `2026120900::cash-${id}`,
  kind: "CSD",
  category: "versamento",
  day: "2026-12-09",
  amount: "500",
  currency: "USD",
  symbol: null,
  status: "registrato",
  journal_id: "j1",
  portfolio_id: "p1",
  portfolio_name: "Reale",
  note: null,
  resolved_by: null,
  resolved_at: null,
  created_at: "2026-12-09T15:00:00Z",
  ...over,
});

const ROWS = [
  move(3, { kind: "UNEXPLAINED", category: "non_spiegato", link_id: "l2", link_name: "eToro reale", broker_id: "etoro:2026-12-10T10:00:00+00:00", amount: "-250", status: "da_registrare", journal_id: null, portfolio_id: null, portfolio_name: null }),
  move(2, { kind: "INT", category: "interessi", amount: "1.23", status: "abbinato", portfolio_name: "Reale" }),
  move(1, { ceo_status: "avvisato", ceo_issue_identifier: "SMT-42" }),
];

const STATUS: CashMovementsStatus = {
  settings: { alerts: true, auto_book: true, ceo: true },
  accounts: [
    { link_id: "l1", name: "Alpaca reale", kind: "alpaca_live", enabled: true, portfolios: [{ id: "p1", name: "Reale" }], last_read_at: "2026-12-10T10:00:00Z", last_outcome: "ok, nessun movimento nuovo", last_error: null, error_since: null },
    { link_id: "l2", name: "eToro reale", kind: "etoro_live", enabled: true, portfolios: [{ id: "p2", name: "Reale eToro" }], last_read_at: "2026-12-10T10:05:00Z", last_outcome: "errore", last_error: "HTTP 503", error_since: "2026-12-10T10:05:00Z" },
  ],
};

let role: "admin" | "viewer" = "admin";
let listUrls: URL[] = [];
let posts: { url: string; body: unknown; key: string | null }[] = [];
let puts: unknown[] = [];

const server = setupServer(
  ...commonHandlers,
  http.get("*/api/auth/me", () => HttpResponse.json({ email: "admin@example.com", totp_enabled: true, role })),
  http.get("*/api/kill-switch", () => HttpResponse.json({ on: false })),
  http.get("*/api/cash-movements/status", () => HttpResponse.json(STATUS)),
  http.get("*/api/cash-movements", ({ request }) => {
    const url = new URL(request.url);
    listUrls.push(url);
    const cat = url.searchParams.get("category");
    return HttpResponse.json(cat ? ROWS.filter((r) => r.category === cat) : ROWS);
  }),
  http.post("*/api/cash-movements/:id/register", async ({ request, params }) => {
    posts.push({ url: request.url, body: await request.json(), key: request.headers.get("Idempotency-Key") });
    return HttpResponse.json({ ...ROWS[0], id: Number(params.id), status: "abbinato" });
  }),
  http.post("*/api/cash-movements/:id/ignore", async ({ request, params }) => {
    posts.push({ url: request.url, body: await request.json(), key: null });
    return HttpResponse.json({ ...ROWS[0], id: Number(params.id), status: "ignorato" });
  }),
  http.put("*/api/cash-movements/settings", async ({ request }) => {
    const body = (await request.json()) as object;
    puts.push(body);
    return HttpResponse.json({ ...STATUS.settings, ...body });
  }),
);
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => {
  server.resetHandlers();
  role = "admin";
  listUrls = [];
  posts = [];
  puts = [];
});
afterAll(() => server.close());

describe("CashMovements", () => {
  it("is in the «Conti e rischio» group", async () => {
    renderApp("/movimenti-conti-reali");
    const nav = await screen.findByRole("navigation", { name: "Navigazione principale" });
    const group = within(nav).getByRole("group", { name: "Conti e rischio" });
    expect(within(group).getByRole("link", { name: "Movimenti dei conti reali" })).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "Movimenti dei conti reali" })).toBeInTheDocument();
  });

  it("lists the movements newest first with their status and the link to the registration", async () => {
    renderApp("/movimenti-conti-reali");
    const table = await screen.findByRole("table", { name: "Movimenti dei conti reali" });
    await within(table).findByText("Non spiegato");
    const rows = within(table).getAllByRole("row");
    expect(rows).toHaveLength(4);
    expect(within(rows[1]).getByText("Non spiegato")).toBeInTheDocument();
    expect(within(rows[1]).getByText("-250,00 $")).toBeInTheDocument();
    expect(within(rows[1]).getByText("Da registrare")).toBeInTheDocument();
    expect(within(rows[1]).getByText("etoro:2026-12-10T10:00:00+00:00")).toBeInTheDocument();
    expect(within(rows[2]).getByText("Abbinato a una registrazione")).toBeInTheDocument();
    expect(within(rows[2]).getByRole("link", { name: /vedi la registrazione/ })).toHaveAttribute("href", "/portafogli/p1");
    expect(within(rows[3]).getByText("Registrato automaticamente")).toBeInTheDocument();
    expect(within(rows[3]).getByText("+500,00 $")).toBeInTheDocument();
    expect(within(rows[3]).getByText("09/12/2026")).toBeInTheDocument();
    // the CEO's Paperclip issue of a 10 % change
    expect(within(rows[3]).getByText("CEO avvisato: SMT-42")).toBeInTheDocument();
    expect(within(rows[2]).queryByText(/CEO/)).not.toBeInTheDocument();
  });

  it("shows each account's last read and error", async () => {
    renderApp("/movimenti-conti-reali");
    const list = await screen.findByRole("list", { name: "Ultima lettura dei conti" });
    expect(within(list).getByText(/ok, nessun movimento nuovo/)).toBeInTheDocument();
    expect(within(list).getByText(/Ultimo errore: HTTP 503/)).toBeInTheDocument();
  });

  it("filters by account and type", async () => {
    const user = userEvent.setup();
    renderApp("/movimenti-conti-reali");
    await screen.findByRole("table", { name: "Movimenti dei conti reali" });
    await waitFor(() => expect(within(screen.getByLabelText("Conto")).getAllByRole("option")).toHaveLength(3));
    await user.selectOptions(screen.getByLabelText("Conto"), "l2");
    await user.selectOptions(screen.getByLabelText("Tipo"), "interessi");
    await waitFor(() => {
      const last = listUrls.at(-1)!;
      expect(last.searchParams.get("link_id")).toBe("l2");
      expect(last.searchParams.get("category")).toBe("interessi");
    });
  });

  it("an admin registers a movement after confirming, with an idempotency key", async () => {
    const user = userEvent.setup();
    renderApp("/movimenti-conti-reali");
    const table = await screen.findByRole("table", { name: "Movimenti dei conti reali" });
    await user.click(await within(table).findByRole("button", { name: "Registra" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Registrare il movimento?")).toBeInTheDocument();
    expect(within(dialog).getByText(/lo registro come prelievo/)).toBeInTheDocument();
    // the only portfolio of the account is chosen already
    expect(within(dialog).getByLabelText("Portafoglio")).toHaveValue("p2");
    await user.click(within(dialog).getByRole("button", { name: "Registra" }));
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0].url).toMatch(/\/api\/cash-movements\/3\/register$/);
    expect(posts[0].body).toEqual({ portfolio_id: "p2" });
    expect(posts[0].key).toBeTruthy();
  });

  it("an admin ignores a movement with a reason", async () => {
    const user = userEvent.setup();
    renderApp("/movimenti-conti-reali");
    const table = await screen.findByRole("table", { name: "Movimenti dei conti reali" });
    await user.click(await within(table).findByRole("button", { name: "Ignora" }));
    const dialog = await screen.findByRole("dialog");
    const confirm = within(dialog).getByRole("button", { name: "Ignora" });
    expect(confirm).toBeDisabled();
    await user.type(within(dialog).getByLabelText("Motivo"), "bonifico di prova");
    await user.click(confirm);
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0].url).toMatch(/\/api\/cash-movements\/3\/ignore$/);
    expect(posts[0].body).toEqual({ reason: "bonifico di prova" });
  });

  it("an admin sets the three switches", async () => {
    const user = userEvent.setup();
    renderApp("/movimenti-conti-reali");
    const alerts = await screen.findByRole("switch", { name: "Avvisi Telegram" });
    const auto = screen.getByRole("switch", { name: "Registrazione automatica (Alpaca)" });
    expect(alerts).toBeChecked();
    expect(auto).toBeChecked();
    await user.click(auto);
    await waitFor(() => expect(puts).toEqual([{ auto_book: false }]));
    const ceo = screen.getByRole("switch", { name: "Avvisa il CEO" });
    expect(ceo).toBeChecked();
    await user.click(ceo);
    await waitFor(() => expect(puts).toEqual([{ auto_book: false }, { ceo: false }]));
  });

  it("a viewer sees the list but no buttons and no switches", async () => {
    role = "viewer";
    renderApp("/movimenti-conti-reali");
    const table = await screen.findByRole("table", { name: "Movimenti dei conti reali" });
    await within(table).findByText("Da registrare");
    expect(within(table).queryByRole("button", { name: "Registra" })).not.toBeInTheDocument();
    expect(within(table).queryByRole("button", { name: "Ignora" })).not.toBeInTheDocument();
    expect(screen.queryByRole("switch")).not.toBeInTheDocument();
  });
});

describe("CashMovements · revisione 15/12", () => {
  it("switching the automatic recording on asks first; off is immediate (2·I2)", async () => {
    server.use(
      http.get("*/api/cash-movements/status", () => HttpResponse.json({ ...STATUS, settings: { ...STATUS.settings, auto_book: false } })),
    );
    const user = userEvent.setup();
    renderApp("/movimenti-conti-reali");
    const auto = await screen.findByRole("switch", { name: "Registrazione automatica (Alpaca)" });
    await user.click(auto);
    const dialog = await screen.findByRole("dialog", { name: "Accendere la registrazione automatica?" });
    expect(dialog).toHaveTextContent(/versamenti, prelievi, interessi e dividendi/);
    expect(dialog).toHaveTextContent("Alpaca reale");
    expect(puts).toEqual([]);
    await user.click(within(dialog).getByRole("button", { name: "Accendi" }));
    await waitFor(() => expect(puts).toEqual([{ auto_book: true }]));
  });

  it("a failed read of the accounts is said, never «Nessun conto reale collegato» (2·I3)", async () => {
    server.use(
      http.get("*/api/cash-movements/status", () => HttpResponse.json({ code: "INTERNAL", message: "boom", details: null }, { status: 500 })),
    );
    renderApp("/movimenti-conti-reali");
    expect(await screen.findByText(/Impossibile leggere i conti reali/)).toBeInTheDocument();
    expect(screen.queryByText("Nessun conto reale collegato.")).not.toBeInTheDocument();
  });
});

