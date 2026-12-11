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

  it("uso 6: the documents' job starts with no model; choosing one asks first", async () => {
    render(<GpuModelli s={gpu({ classificazione: "qwen3-4b-instruct-2507", podcast: "qwen3-4b-instruct-2507",
      documenti: null })} />);
    const doc = screen.getByLabelText("Documenti societari") as HTMLSelectElement;
    expect(doc.value).toBe("");
    expect(within(doc).getByRole("option", { name: /nessuno/ })).toBeDisabled();
    await userEvent.selectOptions(doc, "qwen3-14b");
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cambia modello" }));
    expect(hooks.save.mock.calls[0][0]).toEqual({ documenti: "qwen3-14b" });
  });

  it("uso 6: a viewer reads «nessuno»; an older backend without the job shows no line for it", () => {
    hooks.admin = false;
    const { unmount } = render(<GpuModelli s={gpu({ classificazione: "qwen3-4b-instruct-2507",
      podcast: "qwen3-14b", documenti: null })} />);
    expect(screen.getByTestId("gpu-modello-documenti")).toHaveTextContent("nessuno");
    unmount();
    render(<GpuModelli s={gpu()} />);
    expect(screen.queryByTestId("gpu-modello-documenti")).toBeNull();
  });

  it("nothing from an older backend without the models", () => {
    const { container } = render(<GpuModelli s={{} as GpuStatus} />);
    expect(container).toBeEmptyDOMElement();
  });
});
