import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it } from "vitest";
import type { ExposedTools } from "@/api/hooks/neurographLab";
import { createQueryClient } from "@/queryClient";
import { StrumentiNeurograph } from "./StrumentiNeurograph";

const ANSWER: ExposedTools = {
  agents: ["Market Analyst", "Risk Manager"],
  at: "2026-12-02T21:00:00Z",
  tools: [
    { name: "get_forecast", label_it: "La forchetta di rischio", calls_24h: 0, calls_7d: 0, errors_24h: 0, errors_7d: 0,
      last_call: null, used_by_7d: [] },
    { name: "get_short_check", label_it: "Prima di uno short: i pericoli", calls_24h: 12000, calls_7d: 34000, errors_24h: 2,
      errors_7d: 5, last_call: "2026-12-02T20:15:00Z", used_by_7d: ["Risk Manager"] },
  ],
};

let status = 200;
const server = setupServer(
  http.get("*/api/neurograph-lab/tools", () =>
    status === 200 ? HttpResponse.json(ANSWER) : HttpResponse.json({ code: "INTERNAL", message: "x" }, { status })),
);
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => {
  server.resetHandlers();
  status = 200;
});
afterAll(() => server.close());

function mount() {
  const qc = createQueryClient();
  qc.setDefaultOptions({ queries: { retry: false } });
  return render(
    <QueryClientProvider client={qc}>
      <StrumentiNeurograph />
    </QueryClientProvider>,
  );
}

describe("StrumentiNeurograph", () => {
  it("lists every tool with its use", async () => {
    mount();
    const row = (await screen.findByText("get_short_check")).closest("tr") as HTMLElement;
    expect(within(row).getByText("Prima di uno short: i pericoli")).toBeInTheDocument();
    expect(within(row).getByText(/12\.000/)).toBeInTheDocument();
    expect(within(row).getByText(/34\.000/)).toBeInTheDocument();
    expect(within(row).getByText("2 errori")).toBeInTheDocument();
    expect(within(row).getByText("5 errori")).toBeInTheDocument();
    expect(within(row).getByText("Risk Manager")).toBeInTheDocument();
    const idle = screen.getByText("get_forecast").closest("tr") as HTMLElement;
    expect(within(idle).getByText("mai")).toBeInTheDocument();
    expect(within(idle).getByText("nessuno")).toBeInTheDocument();
    expect(screen.getByText(/tutti gli agenti attivi: Market Analyst, Risk Manager/)).toBeInTheDocument();
  });

  it("says so when the list is not available", async () => {
    status = 500;
    mount();
    expect(await screen.findByRole("alert")).toHaveTextContent("Elenco non disponibile");
  });
});
