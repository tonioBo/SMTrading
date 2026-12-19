import type { RouteObject } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { LINK_ONLY_PATHS, NAV_GROUPS, visibleGroups } from "@/components/navConfig";
import { routes } from "@/routes";

/** every path of the route table, absolute ("/" for the index route) */
function allPaths(list: RouteObject[], base = ""): string[] {
  return list.flatMap((r) => {
    const here = r.index ? base || "/" : r.path === undefined ? null : r.path.startsWith("/") ? r.path : `${base}/${r.path}`;
    const nextBase = here === null ? base : here === "/" ? "" : here;
    return [...(here === null ? [] : [here]), ...allPaths(r.children ?? [], nextBase)];
  });
}

const menuPaths = NAV_GROUPS.flatMap((g) => g.items.map((i) => i.to));

describe("navConfig", () => {
  it("every page of the route table is in the menu or listed as reachable only by a link", () => {
    const missing = allPaths(routes).filter((p) => !menuPaths.includes(p) && !LINK_ONLY_PATHS.includes(p));
    expect(missing).toEqual([]);
  });

  it("menu entries and link-only paths are real routes, none in both lists", () => {
    const paths = allPaths(routes);
    for (const p of [...menuPaths, ...LINK_ONLY_PATHS]) expect(paths).toContain(p);
    expect(menuPaths.filter((p) => LINK_ONLY_PATHS.includes(p))).toEqual([]);
  });

  it("no duplicate entries, labels or groups", () => {
    const labels = NAV_GROUPS.flatMap((g) => g.items.map((i) => i.label));
    expect(new Set(menuPaths).size).toBe(menuPaths.length);
    expect(new Set(labels).size).toBe(labels.length);
    expect(new Set(NAV_GROUPS.map((g) => g.label)).size).toBe(NAV_GROUPS.length);
  });

  it("groups by what one does, the daily ones first and open", () => {
    expect(NAV_GROUPS.map((g) => g.label)).toEqual([
      "Oggi",
      "Conti e rischio",
      "Strategie e ricerca",
      "Agenti",
      "Dati e modelli",
      "Sistema",
    ]);
    expect(NAV_GROUPS.filter((g) => !g.startClosed).map((g) => g.label)).toEqual(["Oggi", "Conti e rischio"]);
    expect(NAV_GROUPS[0].items.map((i) => i.to)).toEqual(["/", "/portafogli", "/segnali", "/posizioni", "/diario-operazioni"]);
  });

  it("the admin-only entries are these six, each last in its group", () => {
    const admin = NAV_GROUPS.flatMap((g) => g.items.filter((i) => i.adminOnly).map((i) => i.to)).sort();
    expect(admin).toEqual(["/commercialista", "/elaborazioni-gpu", "/fiume-flussi", "/registro-attivita", "/regole-automatiche", "/sestante"]);
    for (const g of NAV_GROUPS) {
      // in each group the admin entries do not push everyday entries down (except the paired registers in «Sistema»)
      const firstAdmin = g.items.findIndex((i) => i.adminOnly);
      if (firstAdmin < 0 || g.label === "Sistema") continue;
      expect(g.items.slice(firstAdmin).every((i) => i.adminOnly)).toBe(true);
    }
  });

  it("a viewer gets no admin entries and no group left empty", () => {
    const viewer = visibleGroups(false);
    expect(viewer.flatMap((g) => g.items).some((i) => i.adminOnly)).toBe(false);
    expect(viewer.every((g) => g.items.length > 0)).toBe(true);
    expect(viewer.find((g) => g.label === "Dati e modelli")!.items.map((i) => i.label)).toEqual(["Mercati"]);
    expect(visibleGroups(true)).toEqual(NAV_GROUPS);
    const onlyAdmin = [{ label: "X", items: [{ ...NAV_GROUPS[0].items[0], adminOnly: true }] }];
    expect(visibleGroups(false, onlyAdmin)).toEqual([]);
  });
});
