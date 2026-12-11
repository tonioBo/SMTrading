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

function gpu(scelti: Record<string, string | null> = { classificazione: "qwen3-4b-instruct-2507", podcast: "qwen3-4b-instruct-2507" }): GpuStatus {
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

  it("the agents' digests have no model until one is chosen; «nessuno» sends null", async () => {
    render(<GpuModelli s={gpu({ classificazione: "qwen3-4b-instruct-2507", podcast: "qwen3-4b-instruct-2507", riassunti: null })} />);
    const sel = screen.getByLabelText("Riassunti per gli agenti") as HTMLSelectElement;
    expect(sel.value).toBe("");
    expect(within(sel).getAllByRole("option")).toHaveLength(4);
    expect(within(sel).getByRole("option", { name: "nessuno (spento)" })).toBeInTheDocument();
    await userEvent.selectOptions(sel, "qwen3-14b");
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cambia modello" }));
    expect(hooks.save.mock.calls[0][0]).toEqual({ riassunti: "qwen3-14b" });
  });

  it("choosing «nessuno» for the digests sends null", async () => {
    render(<GpuModelli s={gpu({ classificazione: "qwen3-4b-instruct-2507", podcast: "qwen3-4b-instruct-2507", riassunti: "qwen3-14b" })} />);
    await userEvent.selectOptions(screen.getByLabelText("Riassunti per gli agenti"), "");
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cambia modello" }));
    expect(hooks.save.mock.calls[0][0]).toEqual({ riassunti: null });
  });

  it("a viewer sees «nessuno (spento)» for the digests without a model", () => {
    hooks.admin = false;
    render(<GpuModelli s={gpu({ classificazione: "qwen3-4b-instruct-2507", podcast: "qwen3-4b-instruct-2507", riassunti: null })} />);
    expect(screen.getByTestId("gpu-modello-riassunti")).toHaveTextContent("nessuno (spento)");
  });

  it("nothing from an older backend without the models", () => {
    const { container } = render(<GpuModelli s={{} as GpuStatus} />);
    expect(container).toBeEmptyDOMElement();
  });
});
