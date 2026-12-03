import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation, type RouteObject } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { routes } from "@/routes";

function child(path: string): RouteObject {
  const found = routes.flatMap((r) => r.children ?? []).flatMap((r) => [r, ...(r.children ?? [])]).find((r) => r.path === path);
  if (!found) throw new Error(`no route ${path}`);
  return found;
}

function Where() {
  const { pathname, search } = useLocation();
  return <p>{`${pathname}${search}`}</p>;
}

describe("routes", () => {
  it("«Sestante» lives at /sestante and the old /neurograph links land on it, query kept", () => {
    expect(child("sestante").element).toBeTruthy();
    render(
      <MemoryRouter initialEntries={["/neurograph?simbolo=AAPL&orizzonte=2"]}>
        <Routes>
          <Route path="/neurograph" element={child("neurograph").element} />
          <Route path="/sestante" element={<Where />} />
        </Routes>
      </MemoryRouter>,
    );
    expect(screen.getByText("/sestante?simbolo=AAPL&orizzonte=2")).toBeInTheDocument();
  });
});
