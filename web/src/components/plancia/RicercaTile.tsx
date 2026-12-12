import { MoonStar } from "lucide-react";
import { useRicerca } from "@/api/hooks/ricerca";
import type { RicercaNotte } from "@/api/types";
import { StatusBadge } from "@/components/StatusBadge";
import { formatDay } from "@/lib/goals";
import { ricercaRows } from "@/lib/plancia";
import { Quiet, Stat, Tile, TileBadge } from "./Tile";

const NIGHT: Record<RicercaNotte["stato"], string> = { in_corso: "in corso", completata: "completata", interrotta: "interrotta a fine finestra" };
const ROWS = 3;

/** «Ricerca notturna»: the last night on the PC and the candidates worth a look. */
export function RicercaTile() {
  const { data, isError } = useRicerca();
  const night = data?.notti[0];
  const rows = data ? ricercaRows(data, ROWS) : [];
  return (
    <Tile
      title="Ricerca notturna"
      icon={MoonStar}
      badge={<TileBadge>{night ? `notte del ${formatDay(night.notte).slice(0, 5)}, ${NIGHT[night.stato]}` : "sul PC, di notte"}</TileBadge>}
      to="/ricerca-notturna"
      linkText="Apri Ricerca notturna"
    >
      {isError ? (
        <Quiet error>Ricerca notturna non disponibile</Quiet>
      ) : !data ? (
        <Quiet>Caricamento…</Quiet>
      ) : (
        <>
          {night ? (
            <div className="grid grid-cols-2 gap-3">
              <Stat value={night.combinazioni} label="varianti provate" />
              <Stat value={night.candidate} label="candidate trovate" />
            </div>
          ) : (
            <Quiet>Nessuna notte ancora</Quiet>
          )}
          {rows.length > 0 ? (
            <ul aria-label="Candidate della ricerca" className="text-sm">
              {rows.map((r) => (
                <li key={r.ref} className="flex flex-wrap items-center justify-between gap-2 border-t border-border py-1.5">
                  <span className="min-w-0">{`${r.strategia} · ${r.nome}`}</span>
                  <StatusBadge tone={r.tone}>{r.status}</StatusBadge>
                </li>
              ))}
            </ul>
          ) : (
            <Quiet>Nessuna candidata</Quiet>
          )}
          <span className="text-xs text-muted">Ogni notte dalle 22:30 alle 06:30</span>
        </>
      )}
    </Tile>
  );
}
