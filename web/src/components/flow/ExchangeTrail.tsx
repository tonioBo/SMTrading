import type { FlowExchange } from "@/api/types";
import { cn } from "@/lib/utils";
import { TRAIL_MAX, trailLines } from "./replay";
import { clock, H4 } from "./styles";

/** «Scambi tra agenti»: the trail of the exchanges between agents read from Paperclip —
 * who → who, the time and only the short subject (the issue's title and identifier); the
 * full text stays in Paperclip. Newest first; in replay only those up to the time shown. */

export interface ExchangeTrailProps {
  exchanges: FlowExchange[];
  /** a node's name */
  label: (key: string) => string;
  /** replay: the time shown (server ms), later exchanges hidden; null live */
  until: number | null;
  /** Paperclip not readable: the reason, shown instead of the list */
  note: string | null;
  max?: number;
  className?: string;
}

export function ExchangeTrail({ exchanges, label, until, note, max = TRAIL_MAX, className }: ExchangeTrailProps) {
  const lines = trailLines(exchanges, until, max);
  return (
    <div className={cn("min-w-0", className)}>
      <h4 className={H4} id="flow-exchanges">
        Scambi tra agenti
      </h4>
      <ol aria-labelledby="flow-exchanges" className="m-0 h-[112px] list-none overflow-hidden p-0 text-xs leading-[1.62] text-[#8b99c3]">
        {note && <li className="italic">{note}</li>}
        {!note && lines.length === 0 && <li className="italic">{until === null ? "nessuno scambio nelle ultime 26 ore" : "nessuno scambio fino all'ora mostrata"}</li>}
        {!note &&
          lines.map((e) => {
            const [from, to] = e.path;
            return (
              <li key={e.id} className="truncate" title={`${label(from)} → ${label(to)} · ${e.act_it} · ${e.subject}${e.issue ? ` (${e.issue})` : ""}`}>
                <span className="font-mono">{clock(e.ts)}</span> <b className="font-semibold text-[#9db4ff]">{label(from)}</b> → <b className="font-semibold text-[#9db4ff]">{label(to)}</b>{" "}
                <span className="text-[#cdb8ff]">{e.act_it}</span> · <span className="text-[#e8eeff]">{e.subject}</span>
                {e.issue && <span className="font-mono"> {e.issue}</span>}
              </li>
            );
          })}
      </ol>
    </div>
  );
}
