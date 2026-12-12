import { ShieldAlert } from "lucide-react";
import { useGpu } from "@/api/hooks/gpu";
import { formatClock } from "@/lib/format";
import { sentinellaCase } from "@/lib/plancia";
import { Quiet, Tile, TileBadge } from "./Tile";

const STATE = { attiva: "ok", ferma: "danger", spenta: "neutral" } as const;

/** «Sentinella»: the grave news on the titles held, today. `held`: the titles held on the real accounts. */
export function SentinellaTile({ held }: { held: number | null }) {
  const { data, isError } = useGpu();
  const s = data?.sentinella;
  const last = s?.ultime_gravi[0];
  const gravi = data?.classificazione.gravi_oggi ?? 0;
  return (
    <Tile
      title="Sentinella"
      icon={ShieldAlert}
      badge={s && <TileBadge dot={STATE[s.cieca]}>{s.cieca}</TileBadge>}
      to="/elaborazioni-gpu"
      linkText={gravi > 0 ? `Tutte le ${gravi} notizie gravi di oggi` : "Apri Elaborazioni GPU"}
    >
      {isError ? (
        <Quiet error>Sentinella non disponibile</Quiet>
      ) : !s ? (
        <Quiet>Caricamento…</Quiet>
      ) : (
        <>
          <p className="flex flex-wrap items-baseline gap-x-2">
            <span className={`num text-3xl font-semibold ${s.avvisi_oggi > 0 ? "text-warn" : ""}`}>{s.avvisi_oggi}</span>
            <span className="text-sm text-muted">
              {held == null ? "avvisi oggi sui titoli in posizione" : `avvisi oggi sui ${held} titoli in posizione`}
            </span>
          </p>
          {s.cieca === "ferma" && s.da && <Quiet error>{`Ferma dalle ${formatClock(s.da)}: il modello non risponde`}</Quiet>}
          {last ? (
            <div className="space-y-1 rounded-md bg-bg p-3">
              <p className="text-xs text-muted">
                {`Ultima notizia grave vista, ${sentinellaCase(last.avviso_per)}${last.classificata ? ` · ${formatClock(last.classificata)}` : ""}`}
              </p>
              <p className="text-sm">
                <strong className="num">{last.simbolo}</strong>
                {` · ${last.riassunto || last.titolo}`}
              </p>
            </div>
          ) : (
            <Quiet>Nessuna notizia grave</Quiet>
          )}
        </>
      )}
    </Tile>
  );
}
