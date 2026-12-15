import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { lazyPage } from "@/lib/lazyPage";

describe("lazyPage (revisione 15/12 1·I7)", () => {
  it("shows «Caricamento…» until its chunk arrives, then the page", async () => {
    let resolve: (m: { default: () => JSX.Element }) => void = () => undefined;
    const Page = lazyPage(() => new Promise((r) => (resolve = r)));
    render(<Page />);
    expect(screen.getByText("Caricamento…")).toBeInTheDocument();
    resolve({ default: () => <h1>Pagina</h1> });
    expect(await screen.findByRole("heading", { name: "Pagina" })).toBeInTheDocument();
  });

  it("renders at once once preloaded", async () => {
    let loads = 0;
    const Page = lazyPage(async () => {
      loads += 1;
      return { default: () => <h1>Subito</h1> };
    });
    await Page.preload();
    render(<Page />);
    expect(screen.getByRole("heading", { name: "Subito" })).toBeInTheDocument();
    expect(screen.queryByText("Caricamento…")).toBeNull();
    expect(loads).toBe(1);
  });
});
