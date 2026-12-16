import { useEffect, useState } from "react";

/** `value` once it has not changed for `ms` (a search field: one request when the typing
 * stops, not one per key). */
export function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

/** how long the search fields wait after the last key (revisione 15/12) */
export const SEARCH_DEBOUNCE_MS = 300;
