/** Menu groups opened or closed by hand, remembered per browser (sidebar and phone drawer alike). */
import { useCallback, useState } from "react";

export const MENU_GROUPS_KEY = "smt-menu-gruppi";

function readAll(): Record<string, boolean> {
  try {
    const raw = localStorage.getItem(MENU_GROUPS_KEY);
    const parsed: unknown = raw ? JSON.parse(raw) : {};
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? (parsed as Record<string, boolean>) : {};
  } catch {
    return {}; // storage blocked or broken: the defaults
  }
}

export function useGroupOpen(label: string, defaultOpen: boolean): [boolean, () => void] {
  const [open, setOpen] = useState(() => {
    const saved = readAll()[label];
    return typeof saved === "boolean" ? saved : defaultOpen;
  });
  const toggle = useCallback(() => {
    setOpen((prev) => {
      const next = !prev;
      try {
        localStorage.setItem(MENU_GROUPS_KEY, JSON.stringify({ ...readAll(), [label]: next }));
      } catch {
        // not remembered: the state still applies to this page
      }
      return next;
    });
  }, [label]);
  return [open, toggle];
}
