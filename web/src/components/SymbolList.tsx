import { useState } from "react";

/** Symbols as small chips, the first `max` only: the rest is «+N» (full list in the title)
 * or, when `expandable`, a «+N altri» button that shows them all. */
export function SymbolList({ symbols, max, expandable = false, empty = "—", label }: {
  symbols: string[];
  max: number;
  /** false inside a clickable row (no button in a button): the full list stays in the title */
  expandable?: boolean;
  empty?: string;
  label?: string;
}) {
  const [all, setAll] = useState(false);
  if (symbols.length === 0) return <span className="text-xs text-muted">{empty}</span>;
  const hidden = symbols.length - max;
  const shown = all || hidden <= 0 ? symbols : symbols.slice(0, max);
  return (
    <span aria-label={label} className="flex flex-wrap items-center gap-1" title={hidden > 0 && !all ? symbols.join(", ") : undefined}>
      {shown.map((s) => (
        <span key={s} className="num rounded border border-border px-1.5 text-xs leading-5">
          {s}
        </span>
      ))}
      {hidden > 0 &&
        (expandable ? (
          <button type="button" className="whitespace-nowrap text-xs text-accent hover:underline" aria-expanded={all} onClick={() => setAll(!all)}>
            {all ? "mostra meno" : `+${hidden} ${hidden === 1 ? "altro" : "altri"}`}
          </button>
        ) : (
          <span className="whitespace-nowrap text-xs text-muted">{`+${hidden}`}</span>
        ))}
    </span>
  );
}
