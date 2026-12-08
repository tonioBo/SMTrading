import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import type { ReactElement } from "react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import type { LabGuard } from "@/api/types";
import { LabGuardBox } from "@/components/LabGuardBox";
import { commonHandlers } from "@/test/handlers";
import { createQueryClient } from "@/queryClient";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const NOW = Date.now();
const iso = (minAgo: number) => new Date(NOW - minAgo * 60_000).toISOString();

const GUARD: LabGuard = {
  threshold: 70,
  threshold_min: 30,
  threshold_max: 100,
  five_hour_threshold: 95,
  five_hour_threshold_min: 50,
  five_hour_threshold_max: 100,
  week_pct: 41.6,
  week_resets_at: "2026-12-11T09:00:00+00:00",
  five_hour_pct: 12,
  five_hour_resets_at: null,
  fetched_at: iso(5),
  data_age_min: 5,
  data_old: false,
  state: "attiva",
  since: iso(600),
  reason: "settimana 42% < 70%",
  paused_for: null,
  checked_at: iso(3),
  stale: false,
};

function renderWithProviders(ui: ReactElement) {
  return render(<QueryClientProvider client={createQueryClient()}>{ui}</QueryClientProvider>);
}

let role = "viewer";
const puts: unknown[] = [];
const server = setupServer(
  http.get("*/api/auth/me", () => HttpResponse.json({ email: "x@example.com", role, totp_enabled: false })),
  http.put("*/api/lab/guard", async ({ request }) => {
    const body = (await request.json()) as { threshold?: number; five_hour_threshold?: number };
    puts.push(body);
    return HttpResponse.json({ ...GUARD, ...body });
  }),
  ...commonHandlers,
);
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => {
  server.resetHandlers();
  puts.length = 0;
  role = "viewer";
});
afterAll(() => server.close());

describe("LabGuardBox", () => {
  it("a viewer sees the usage, the threshold read only and «ricerca attiva»", async () => {
    renderWithProviders(<LabGuardBox guard={GUARD} />);
    const box = screen.getByRole("group", { name: "Consumo dell'abbonamento" });
    expect(box).toHaveTextContent("42%");
    expect(box).toHaveTextContent("Settimana: si ferma oltre il 70%");
    expect(box).toHaveTextContent("5 ore: si ferma oltre il 95%");
    expect(box).toHaveTextContent("5 ore 12%");
    expect(box).toHaveTextContent("ricerca attiva");
    expect(box).toHaveTextContent("dato di 5 min fa");
    await screen.findByText(/ricerca attiva/);
    expect(within(box).queryByRole("spinbutton")).not.toBeInTheDocument();
    expect(within(box).queryByRole("button", { name: /salva/i })).not.toBeInTheDocument();
  });

  it("paused: since when, and when it resumes", () => {
    renderWithProviders(<LabGuardBox guard={{ ...GUARD, week_pct: 74, state: "pausa", since: "2026-12-08T20:40:00+00:00" }} />);
    const box = screen.getByRole("group", { name: "Consumo dell'abbonamento" });
    expect(box).toHaveTextContent(/in pausa per consumo dal 08\/12 21:40/);
    expect(box).toHaveTextContent("riprende da sola");
  });

  it("the 5-hour usage with its reset time", () => {
    const resets = new Date(NOW + 2 * 3600_000).toISOString();
    renderWithProviders(<LabGuardBox guard={{ ...GUARD, five_hour_pct: 63, five_hour_resets_at: resets }} />);
    const box = screen.getByRole("group", { name: "Consumo dell'abbonamento" });
    expect(box).toHaveTextContent(/5 ore 63% \(si azzera alle (\d\d\/\d\d )?\d\d:\d\d\)/);
  });

  it("paused for the 5 hours: until the 5-hour reset", () => {
    const resets = new Date(NOW + 2 * 3600_000).toISOString();
    renderWithProviders(
      <LabGuardBox guard={{ ...GUARD, five_hour_pct: 96, five_hour_resets_at: resets, state: "pausa", paused_for: "five_hour", since: iso(10) }} />,
    );
    const box = screen.getByRole("group", { name: "Consumo dell'abbonamento" });
    expect(box).toHaveTextContent(/in pausa per le 5 ore fino alle (\d\d\/\d\d )?\d\d:\d\d/);
    expect(box).not.toHaveTextContent("azzeramento della settimana");
  });

  it("old data and a silent guard are warned about", () => {
    renderWithProviders(<LabGuardBox guard={{ ...GUARD, data_age_min: 95, data_old: true, stale: true, checked_at: "2026-12-08T10:00:00+00:00" }} />);
    const box = screen.getByRole("group", { name: "Consumo dell'abbonamento" });
    expect(within(box).getByText(/dato di 1 h 35 min fa/)).toHaveClass("text-warn");
    expect(box).toHaveTextContent(/la guardia non controlla dal/);
  });

  it("never reported and switched off by hand", () => {
    const { unmount } = renderWithProviders(<LabGuardBox guard={{ ...GUARD, week_pct: null, fetched_at: null, data_age_min: null, data_old: true, state: null, checked_at: null, stale: true }} />);
    expect(screen.getByRole("group", { name: "Consumo dell'abbonamento" })).toHaveTextContent("la guardia non ha ancora riferito");
    unmount();
    renderWithProviders(<LabGuardBox guard={{ ...GUARD, state: "spenta" }} />);
    expect(screen.getByRole("group", { name: "Consumo dell'abbonamento" })).toHaveTextContent("ricerca spenta a mano");
  });

  it("an admin edits the threshold, 30–100 checked before saving", async () => {
    role = "admin";
    const user = userEvent.setup();
    renderWithProviders(<LabGuardBox guard={GUARD} />);
    const input = await screen.findByRole("spinbutton", { name: "Soglia di consumo settimanale (%)" });
    const save = screen.getByRole("button", { name: "Salva soglia" });
    expect(save).toBeDisabled(); // unchanged
    await user.clear(input);
    await user.type(input, "101");
    expect(screen.getByRole("alert")).toHaveTextContent("un numero intero da 30 a 100");
    expect(save).toBeDisabled();
    await user.clear(input);
    await user.type(input, "29");
    expect(save).toBeDisabled();
    await user.clear(input);
    await user.type(input, "85");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    await user.click(save);
    await vi.waitFor(() => expect(puts).toEqual([{ threshold: 85 }]));
  });

  it("an admin edits the 5-hour threshold, 50–100 checked before saving", async () => {
    role = "admin";
    const user = userEvent.setup();
    renderWithProviders(<LabGuardBox guard={GUARD} />);
    const input = await screen.findByRole("spinbutton", { name: "Soglia di consumo delle 5 ore (%)" });
    expect(input).toHaveValue(95);
    const save = screen.getByRole("button", { name: "Salva soglia delle 5 ore" });
    expect(save).toBeDisabled();
    await user.clear(input);
    await user.type(input, "49");
    expect(screen.getByRole("alert")).toHaveTextContent("un numero intero da 50 a 100");
    expect(save).toBeDisabled();
    await user.clear(input);
    await user.type(input, "90");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    await user.click(save);
    await vi.waitFor(() => expect(puts).toEqual([{ five_hour_threshold: 90 }]));
  });
});
