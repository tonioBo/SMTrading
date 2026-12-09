import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { MENU_GROUPS_KEY, useGroupOpen } from "@/lib/menuGroups";

afterEach(() => localStorage.removeItem(MENU_GROUPS_KEY));

describe("useGroupOpen", () => {
  it("starts from the default, remembers the choice per group", () => {
    const a = renderHook(() => useGroupOpen("Agenti", false));
    expect(a.result.current[0]).toBe(false);
    act(() => a.result.current[1]());
    expect(a.result.current[0]).toBe(true);
    expect(JSON.parse(localStorage.getItem(MENU_GROUPS_KEY)!)).toEqual({ Agenti: true });
    const oggi = renderHook(() => useGroupOpen("Oggi", true));
    act(() => oggi.result.current[1]());
    expect(JSON.parse(localStorage.getItem(MENU_GROUPS_KEY)!)).toEqual({ Agenti: true, Oggi: false });
    // a new page load reads it back
    expect(renderHook(() => useGroupOpen("Agenti", false)).result.current[0]).toBe(true);
    expect(renderHook(() => useGroupOpen("Oggi", true)).result.current[0]).toBe(false);
  });

  it("falls back to the default with a broken or blocked storage", () => {
    localStorage.setItem(MENU_GROUPS_KEY, "{not json");
    expect(renderHook(() => useGroupOpen("Sistema", false)).result.current[0]).toBe(false);
    const spy = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    try {
      const h = renderHook(() => useGroupOpen("Oggi", true));
      expect(h.result.current[0]).toBe(true);
      act(() => h.result.current[1]()); // still toggles on the page
      expect(h.result.current[0]).toBe(false);
    } finally {
      spy.mockRestore();
    }
  });
});
