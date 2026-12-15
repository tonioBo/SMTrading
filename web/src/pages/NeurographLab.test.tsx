import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { LabAnswer } from "@/api/hooks/neurographLab";
import { ApiError } from "@/api/client";
import NeurographLab from "./NeurographLab";

const hooks = vi.hoisted(() => ({ useNeurographLab: vi.fn(), useBracketOdds: vi.fn(), mutate: vi.fn(), admin: true }));
vi.mock("@/api/hooks/auth", async (orig) => ({
  ...(await orig<typeof import("@/api/hooks/auth")>()),
  useIsAdmin: () => hooks.admin,
  useMe: () => ({ isLoading: false, data: { role: hooks.admin ? "admin" : "viewer" } }),
}));
vi.mock("@/api/hooks/neurographLab", async (orig) => ({
  ...(await orig<typeof import("@/api/hooks/neurographLab")>()),
  useNeurographLab: hooks.useNeurographLab,
  useBracketOdds: hooks.useBracketOdds,
}));
vi.mock("@/components/NeurographRaccolta", () => ({ NeurographRaccolta: () => null }));
vi.mock("@/components/StoricoNeurograph", () => ({ StoricoNeurograph: () => null }));
vi.mock("@/components/StrumentiNeurograph", () => ({ StrumentiNeurograph: () => <div data-testid="strumenti" /> }));
vi.mock("@/components/PostaSestante", () => ({ PostaSestante: () => <div data-testid="posta" /> }));
vi.mock("@/components/IndirizzoSestante", () => ({ IndirizzoSestante: () => null }));
vi.mock("@/components/IstantaneaLab", () => ({ IstantaneaLab: () => <div data-testid="istantanea-lab" /> }));
vi.mock("@/components/charts", async (orig) => ({
  ...(await orig<typeof import("@/components/charts")>()),
  PriceChart: ({ overlays, lines }: { overlays: { key: string }[]; lines: { kind: string }[] }) => (
    <div data-testid="chart">{[...overlays.map((o) => o.key), ...lines.map((l) => l.kind)].join(",")}</div>
  ),
}));

const BARS = Array.from({ length: 30 }, (_, i) => ({
  ts: new Date(Date.UTC(2026, 9, 1 + i)).toISOString(), open: "100", high: "101", low: "99", close: String(100 + i), volume: "10",
}));

const ANSWER: LabAnswer = {
  symbol: "AAPL", name: "Apple Inc.", asset_class: "us_equity", timeframe: "1d", horizon: 2, bars: BARS, error: null,
  regime: {
    model: "har_eventi", volatility: { sigma_pct: 2.1, recent_pct: 1.9, percentile: 0.81, level: "high", history_bars: 580 },
    movement: { return_20_pct: 4.2, return_60_pct: -3.5, from_high_20_pct: -1, from_high_252_pct: -12.3, position_252: 0.4, bars_used: 252 },
    together: { avg_correlation_20: 0.31, percentile: 0.88, level: "high", symbols: 99, as_of: "2026-11-27" },
    events: [], open_gap: null, note: "",
  },
  forecast: {
    symbol: "AAPL", timeframe: "1d", horizon: 2, model: "har_eventi", as_of: "", last_close: "129", bars_used: 600,
    sigma_pct: "2.10", range80_pct: ["-2.69", "2.69"], range80_price: ["125.5", "132.5"],
    steps: [{ step: 1, price: { q10: "126", q50: "129", q90: "132" } }, { step: 2, price: { q10: "125.5", q50: "129", q90: "132.5" } }],
    events: [{ type: "earnings", date: "2026-12-02", in_bars: 2 }],
    note: "Risk range, not a direction.",
  },
};

function page(url = "/sestante?simbolo=AAPL&orizzonte=2") {
  return render(
    <MemoryRouter initialEntries={[url]}>
      <NeurographLab />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  hooks.admin = true;
  hooks.mutate.mockReset();
  hooks.useNeurographLab.mockReturnValue({ data: ANSWER, isPending: false, isError: false });
  hooks.useBracketOdds.mockReturnValue({ mutate: hooks.mutate, reset: vi.fn(), isPending: false, isError: false, data: undefined });
});

describe("NeurographLab", () => {
  it("asks nothing before a symbol", () => {
    hooks.useNeurographLab.mockReturnValue({ data: undefined, isPending: true, isError: false });
    page("/sestante");
    expect(screen.getByText("Scegli uno strumento per vedere i segnali.")).toBeInTheDocument();
    expect(hooks.useNeurographLab).toHaveBeenCalledWith("", "1d", 5);
    expect(screen.getByTestId("strumenti")).toBeInTheDocument(); // the exposed tools, also without a symbol
    expect(screen.getByTestId("istantanea-lab")).toBeInTheDocument(); // the lab's nightly snapshot switch
  });

  it("shows the forecast's numbers and its range on the chart", () => {
    page();
    expect(hooks.useNeurographLab).toHaveBeenCalledWith("AAPL", "1d", 2);
    expect(screen.getByText("har_eventi")).toBeInTheDocument();
    expect(screen.getByText("125,5 – 132,5")).toBeInTheDocument();
    expect(screen.getByText(/Trimestrale 02\/12/)).toBeInTheDocument();
    expect(screen.getByTestId("chart")).toHaveTextContent("q90,q50,q10");
    const r = screen.getByTestId("regime");
    expect(r).toHaveTextContent("81° percentile del titolo");
    expect(r).toHaveTextContent("+4,2 % a 20 barre");
    expect(r).toHaveTextContent("−12,3 %".replace("−", "-"));
  });

  it("keeps the bars when Sestante does not answer", () => {
    hooks.useNeurographLab.mockReturnValue({
      data: { ...ANSWER, forecast: null, error: { code: "PROVIDER_UNAVAILABLE", message: "Sestante did not answer: ReadTimeout" } },
      isPending: false, isError: false,
    });
    page();
    // revisione 15/12 (2·I5): in Italian, said once, the original only in the details
    const status = screen.getByRole("status");
    expect(status).toHaveTextContent("Sestante non risponde (il suo PC è acceso? la VPN è attiva?). Le barre restano.");
    expect(status).not.toHaveTextContent(/Il Sestante non ha risposto: Sestante/);
    expect(screen.getByTestId("chart")).toHaveTextContent("");
  });

  it("says Sestante's refusal in Italian, without the variable name (revisione 15/12 2·I5)", () => {
    hooks.useNeurographLab.mockReturnValue({
      data: undefined, isPending: false, isError: true,
      error: new ApiError(503, "PROVIDER_UNAVAILABLE", "Sestante is not configured or its tools are switched off (Sestante page, SMT_NEUROGRAPH_URL)"),
    });
    page();
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("Sestante non è configurato o è spento");
    expect(document.body.textContent).not.toMatch(/NEUROGRAPH|Neurograph/);
  });

  it("sends the bracket and draws its levels", async () => {
    const { rerender } = page();
    await userEvent.type(screen.getByLabelText("Stop"), "120,5");
    await userEvent.type(screen.getByLabelText("Obiettivo"), "140");
    await userEvent.click(screen.getByRole("button", { name: "Calcola le probabilità" }));
    expect(hooks.mutate).toHaveBeenCalledWith({ side: "buy", stop: 120.5, target: 140, entry: undefined, timeframe: "1d", horizon: 10 });
    hooks.useBracketOdds.mockReturnValue({
      mutate: hooks.mutate, reset: vi.fn(), isPending: false, isError: false,
      data: {
        symbol: "AAPL", side: "buy", entry: "129", stop: "120.5", target: "140", horizon: 10, model: "har_eventi",
        p_target_first: "0.412", p_stop_first: "0.533", p_neither: "0.055", avg_bars_to_exit: "6.1", gain_pct: "8.53",
        loss_pct: "6.59", expected_pct_after_costs: "-0.20", events: [], note: "Odds from the distances only.",
      },
    });
    rerender(
      <MemoryRouter initialEntries={["/sestante?simbolo=AAPL&orizzonte=2"]}>
        <NeurographLab />
      </MemoryRouter>,
    );
    expect(screen.getByText("41 %")).toBeInTheDocument();
    expect(screen.getByText("53 %")).toBeInTheDocument();
    expect(screen.getByTestId("chart")).toHaveTextContent("entry,stop,target");
  });
});

describe("Sestante · revisione 15/12 (2·M3)", () => {
  it("a viewer is told the page is for administrators, and Sestante is never asked", () => {
    hooks.admin = false;
    hooks.useNeurographLab.mockClear();
    page();
    expect(screen.getByText("Questa pagina è riservata agli amministratori.")).toBeInTheDocument();
    expect(hooks.useNeurographLab).not.toHaveBeenCalled();
  });

  it("the horizon is applied with «Calcola», not at every key", async () => {
    const user = userEvent.setup();
    page();
    const field = screen.getAllByLabelText("Orizzonte (barre)")[0];
    await user.clear(field);
    await user.type(field, "12");
    expect(hooks.useNeurographLab).not.toHaveBeenCalledWith("AAPL", "1d", 12);
    expect(hooks.useNeurographLab).not.toHaveBeenCalledWith("AAPL", "1d", 1);
    await user.click(screen.getByRole("button", { name: "Calcola" }));
    expect(hooks.useNeurographLab).toHaveBeenLastCalledWith("AAPL", "1d", 12);
  });
});

