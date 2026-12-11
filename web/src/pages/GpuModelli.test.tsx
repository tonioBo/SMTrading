import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { GpuStatus } from "@/api/hooks/gpu";
import { GpuModelli } from "./GpuModelli";

const hooks = vi.hoisted(() => ({ admin: true, save: vi.fn() }));
vi.mock("@/api/hooks/auth", () => ({ useIsAdmin: () => hooks.admin }));
vi.mock("@/api/hooks/gpu", async (orig) => ({
  ...(await orig<typeof import("@/api/hooks/gpu")>()),
  useSaveGpuModels: () => ({ mutate: hooks.save, isPending: false, error: null }),
}));

const DISPONIBILI = [
  { nome: "qwen3-4b-instruct-2507", etichetta: "Qwen3 4B Instruct 2507 (2,5 GB, sta anche sulla Radeon RX 580)" },
  { nome: "qwen3-14b", etichetta: "Qwen3 14B (9 GB, solo sulla scheda NVIDIA da 16 GB)" },
  { nome: "qwen3-30b-a3b-instruct-2507", etichetta: "Qwen3 30B-A3B Instruct 2507 (18,6 GB, scheda NVIDIA + memoria del PC)" },
];

function gpu(scelti = { classificazione: "qwen3-4b-instruct-2507", podcast: "qwen3-4b-instruct-2507" }): GpuStatus {
  return { modelli: { scelti, disponibili: DISPONIBILI, predefinito: "qwen3-4b-instruct-2507" } } as GpuStatus;
}

beforeEach(() => {
  hooks.admin = true;
  hooks.save.mockReset();
});

describe("GpuModelli", () => {
  it("shows the model of each job; an admin picks one and confirms, only that job is sent", async () => {
    render(<GpuModelli s={gpu()} />);
    const cls = screen.getByLabelText("Classificazione delle notizie") as HTMLSelectElement;
    expect(cls.value).toBe("qwen3-4b-instruct-2507");
    expect(within(cls).getAllByRole("option")).toHaveLength(3);
    await userEvent.selectOptions(cls, "qwen3-14b");
    expect(hooks.save).not.toHaveBeenCalled();
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText(/passare a qwen3-14b/)).toBeInTheDocument();
    expect(within(dialog).getByText(/nuova versione della classificazione/)).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Cambia modello" }));
    expect(hooks.save.mock.calls[0][0]).toEqual({ classificazione: "qwen3-14b" });
  });

  it("a viewer reads the models without a picker", () => {
    hooks.admin = false;
    render(<GpuModelli s={gpu({ classificazione: "qwen3-4b-instruct-2507", podcast: "qwen3-14b" })} />);
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(screen.getByTestId("gpu-modello-podcast")).toHaveTextContent("Qwen3 14B (9 GB");
  });

  it("«prima dei conti» has no model by default; an admin picks one or takes it away", async () => {
    const { rerender } = render(<GpuModelli s={gpu({ classificazione: "qwen3-4b-instruct-2507",
      podcast: "qwen3-4b-instruct-2507", prima_dei_conti: null } as never)} />);
    const sel = screen.getByLabelText("Schede «prima dei conti»") as HTMLSelectElement;
    expect(sel.value).toBe("");
    expect(within(sel).getAllByRole("option")).toHaveLength(4);
    await userEvent.selectOptions(sel, "qwen3-14b");
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cambia modello" }));
    expect(hooks.save.mock.calls[0][0]).toEqual({ prima_dei_conti: "qwen3-14b" });
    rerender(<GpuModelli s={gpu({ classificazione: "qwen3-4b-instruct-2507", podcast: "qwen3-4b-instruct-2507",
      prima_dei_conti: "qwen3-14b" } as never)} />);
    await userEvent.selectOptions(screen.getByLabelText("Schede «prima dei conti»"), "");
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText(/togliere il modello/)).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Cambia modello" }));
    expect(hooks.save.mock.calls[1][0]).toEqual({ prima_dei_conti: null });
  });

  it("a viewer sees «nessuno» for a job without a model", () => {
    hooks.admin = false;
    render(<GpuModelli s={gpu({ classificazione: "qwen3-4b-instruct-2507", podcast: "qwen3-14b",
      prima_dei_conti: null } as never)} />);
    expect(screen.getByTestId("gpu-modello-prima_dei_conti")).toHaveTextContent("nessuno: lavoro fermo");
  });

  it("an older backend without the «prima dei conti» job: not shown", () => {
    render(<GpuModelli s={gpu()} />);
    expect(screen.queryByLabelText("Schede «prima dei conti»")).toBeNull();
  });

  it("nothing from an older backend without the models", () => {
    const { container } = render(<GpuModelli s={{} as GpuStatus} />);
    expect(container).toBeEmptyDOMElement();
  });
});
