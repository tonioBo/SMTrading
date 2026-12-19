import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { GpuModelli as GpuModelliT, GpuStatus } from "@/api/hooks/gpu";
import { GpuModelli } from "./GpuModelli";

const hooks = vi.hoisted(() => ({ admin: true, save: vi.fn() }));
vi.mock("@/api/hooks/auth", () => ({ useIsAdmin: () => hooks.admin }));
vi.mock("@/api/hooks/gpu", async (orig) => ({
  ...(await orig<typeof import("@/api/hooks/gpu")>()),
  useSaveGpuModels: () => ({ mutate: hooks.save, isPending: false, error: null }),
}));

type GpuModelliScelti = GpuModelliT["scelti"];
const DISPONIBILI = [
  { nome: "qwen3-4b-instruct-2507", etichetta: "Qwen3 4B Instruct 2507 (2,5 GB)" },
  { nome: "qwen3-14b", etichetta: "Qwen3 14B (9 GB, solo sulla scheda NVIDIA da 16 GB)" },
  { nome: "qwen3.6-35b-a3b", etichetta: "Qwen3.6 35B-A3B (17,7 GB, scheda NVIDIA + memoria del PC)" },
];

function gpu(scelti: GpuModelliScelti = { classificazione: "qwen3-4b-instruct-2507", podcast: "qwen3-4b-instruct-2507" }): GpuStatus {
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

  it("the European sources' translation has no model until chosen; «nessun modello» sends an empty name", async () => {
    render(<GpuModelli s={{ modelli: { scelti: { classificazione: "qwen3-4b-instruct-2507",
      podcast: "qwen3-4b-instruct-2507", fonti_eu: null }, opzionali: ["fonti_eu"], disponibili: DISPONIBILI,
      predefinito: "qwen3-4b-instruct-2507" } } as GpuStatus} />);
    const eu = screen.getByLabelText("Traduzione fonti europee") as HTMLSelectElement;
    expect(eu.value).toBe("");
    expect(within(eu).getAllByRole("option")).toHaveLength(4);
    expect(within(screen.getByLabelText("Classificazione delle notizie")).getAllByRole("option")).toHaveLength(3);
    await userEvent.selectOptions(eu, "qwen3-14b");
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cambia modello" }));
    expect(hooks.save.mock.calls[0][0]).toEqual({ fonti_eu: "qwen3-14b" });
  });

  it("an older backend without the European job shows only its jobs", () => {
    render(<GpuModelli s={gpu()} />);
    expect(screen.queryByLabelText("Traduzione fonti europee")).toBeNull();
  });

  it("«umore dei social» without a model: «nessuno», the job stays still until an admin picks one", async () => {
    const base = { classificazione: "qwen3-4b-instruct-2507", podcast: "qwen3-4b-instruct-2507" };
    render(<GpuModelli s={gpu({ ...base, umore: null })} />);
    const umore = screen.getByLabelText("Umore dei social") as HTMLSelectElement;
    expect(umore.value).toBe("");
    expect(within(umore).getByRole("option", { name: "nessuno (lavoro fermo)" })).toBeInTheDocument();
    await userEvent.selectOptions(umore, "qwen3-14b");
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cambia modello" }));
    expect(hooks.save.mock.calls[0][0]).toEqual({ umore: "qwen3-14b" });
  });

  it("a viewer reads «nessuno» for a job without a model", () => {
    hooks.admin = false;
    render(<GpuModelli s={gpu({ classificazione: "qwen3-4b-instruct-2507", podcast: "qwen3-4b-instruct-2507", umore: null })} />);
    expect(screen.getByTestId("gpu-modello-umore")).toHaveTextContent("nessuno (lavoro fermo)");
  });

  it("the agents' digests have no model until one is chosen; «nessuno» sends null", async () => {
    render(<GpuModelli s={gpu({ classificazione: "qwen3-4b-instruct-2507", podcast: "qwen3-4b-instruct-2507", riassunti: null })} />);
    const sel = screen.getByLabelText("Riassunti per gli agenti") as HTMLSelectElement;
    expect(sel.value).toBe("");
    expect(within(sel).getAllByRole("option")).toHaveLength(4);
    expect(within(sel).getByRole("option", { name: "nessuno (lavoro fermo)" })).toBeInTheDocument();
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

  it("a viewer sees «nessuno (lavoro fermo)» for the digests without a model", () => {
    hooks.admin = false;
    render(<GpuModelli s={gpu({ classificazione: "qwen3-4b-instruct-2507", podcast: "qwen3-4b-instruct-2507", riassunti: null })} />);
    expect(screen.getByTestId("gpu-modello-riassunti")).toHaveTextContent("nessuno (lavoro fermo)");
  });

  it("uso 6: the documents' job starts with no model; choosing one asks first", async () => {
    render(<GpuModelli s={gpu({ classificazione: "qwen3-4b-instruct-2507", podcast: "qwen3-4b-instruct-2507",
      documenti: null })} />);
    const doc = screen.getByLabelText("Documenti societari") as HTMLSelectElement;
    expect(doc.value).toBe("");
    // integrazione/usi-4-9: «nessuno» is selectable for every job of UNSET_JOBS (it sends null), as for usi 4, 5, 9
    expect(within(doc).getByRole("option", { name: /nessuno/ })).toBeEnabled();
    await userEvent.selectOptions(doc, "qwen3-14b");
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cambia modello" }));
    expect(hooks.save.mock.calls[0][0]).toEqual({ documenti: "qwen3-14b" });
  });

  it("E22: the pictures' job offers the vision models only, the others never do", async () => {
    const s = gpu({ classificazione: "qwen3-4b-instruct-2507", podcast: "qwen3-4b-instruct-2507", visione: null });
    s.modelli!.per_lavoro = { visione: [{ nome: "qwen3-vl-8b-instruct", etichetta: "Qwen3-VL 8B" }] };
    render(<GpuModelli s={s} />);
    const occhi = screen.getByLabelText("Immagini dei documenti");
    expect(within(occhi).getAllByRole("option").map((o) => o.textContent)).toEqual(["nessuno (lavoro fermo)", "Qwen3-VL 8B"]);
    expect(within(screen.getByLabelText("Classificazione delle notizie")).queryByRole("option", { name: "Qwen3-VL 8B" })).toBeNull();
    await userEvent.selectOptions(occhi, "qwen3-vl-8b-instruct");
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cambia modello" }));
    expect(hooks.save.mock.calls[0][0]).toEqual({ visione: "qwen3-vl-8b-instruct" });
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
    expect(screen.getByTestId("gpu-modello-prima_dei_conti")).toHaveTextContent("nessuno (lavoro fermo)");
  });

  it("an older backend without the «prima dei conti» job: not shown", () => {
    render(<GpuModelli s={gpu()} />);
    expect(screen.queryByLabelText("Schede «prima dei conti»")).toBeNull();
  });

  it("the conference calls' summary has no model until chosen; choosing sends only that job", async () => {
    render(<GpuModelli s={gpu({ classificazione: "qwen3-4b-instruct-2507", podcast: "qwen3-4b-instruct-2507",
      conference_call: null })} />);
    const cc = screen.getByLabelText("Riassunto delle conference call") as HTMLSelectElement;
    expect(cc.value).toBe("");
    // integrazione/usi-4-9: one «nessuno (lavoro fermo)» option, selectable, for every job of UNSET_JOBS
    expect(within(cc).getByRole("option", { name: "nessuno (lavoro fermo)" })).toBeEnabled();
    await userEvent.selectOptions(cc, "qwen3-14b");
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText(/Senza un modello scelto il lavoro non fa nulla/)).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Cambia modello" }));
    expect(hooks.save.mock.calls[0][0]).toEqual({ conference_call: "qwen3-14b" });
  });

  it("a viewer reads «nessuno»; a backend without the job does not show it", () => {
    hooks.admin = false;
    const { unmount } = render(<GpuModelli s={gpu({ classificazione: "qwen3-4b-instruct-2507",
      podcast: "qwen3-4b-instruct-2507", conference_call: null })} />);
    expect(screen.getByTestId("gpu-modello-conference_call")).toHaveTextContent("nessuno (lavoro fermo)");
    unmount();
    render(<GpuModelli s={gpu()} />);
    expect(screen.queryByTestId("gpu-modello-conference_call")).toBeNull();
  });

  it("nothing from an older backend without the models", () => {
    const { container } = render(<GpuModelli s={{} as GpuStatus} />);
    expect(container).toBeEmptyDOMElement();
  });
});
