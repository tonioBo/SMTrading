import { MessageCircle, TriangleAlert } from "lucide-react";
import { useGpuUmore, type UmoreSegnale, type UmoreTitolo } from "@/api/hooks/gpu";
import { StatusBadge } from "@/components/StatusBadge";
import { formatClock, formatDecimal } from "@/lib/format";
import { tonePosition } from "@/lib/plancia";
import { cn } from "@/lib/utils";
import { Quiet, Stat, Tile, TileBadge } from "./Tile";

const SEGNALE: Record<UmoreSegnale, string> = {
  picco_menzioni: "picco di menzioni",
  tono_crollato: "tono crollato",
  possibile_pump: "possibile pump",
};

const MAX_TITLES = 4;

const tone2 = (v: string | null) => (v == null ? "—" : formatDecimal(v, 2));

/** The average tone on a -2..+2 bar, 0 marked in the middle. */
function ToneBar({ t }: { t: UmoreTitolo }) {
  const pos = tonePosition(t.tono_medio);
  const negative = t.tono_medio != null && Number(t.tono_medio) < 0;
  return (
    <div className="space-y-1">
      <div className="flex justify-between text-xs text-muted">
        <span>Tono medio</span>
        <strong className={cn("num", negative ? "text-warn" : "text-fg")}>{tone2(t.tono_medio)}</strong>
      </div>
      <div
        role="meter"
        aria-label={`Tono medio di ${t.simbolo}`}
        aria-valuemin={-2}
        aria-valuemax={2}
        aria-valuenow={t.tono_medio == null ? undefined : Number(t.tono_medio)}
        className="relative h-1.5 rounded-full bg-border"
      >
        <span aria-hidden className="absolute -top-1 left-1/2 h-3.5 w-px bg-muted" />
        {pos != null && (
          <span
            aria-hidden
            className={cn("absolute -top-[3px] h-3 w-3 -translate-x-1/2 rounded-full border-2 border-card", negative ? "bg-warn" : "bg-accent")}
            style={{ left: `${pos}%` }}
          />
        )}
      </div>
      <div className="flex justify-between text-[11px] text-muted">
        <span>−2 negativo</span>
        <span>0</span>
        <span>+2 positivo</span>
      </div>
    </div>
  );
}

function Alert({ t }: { t: UmoreTitolo }) {
  return (
    <div className="space-y-2 rounded-md border border-warn/50 bg-warn/10 p-3">
      <p className="flex items-center gap-2 font-semibold text-warn">
        <TriangleAlert className="h-4 w-4" aria-hidden />
        {`Avviso: ${t.simbolo}, in posizione`}
      </p>
      <p className="text-sm">
        {`${t.menzioni} menzioni oggi, contro una media di ${tone2(t.media_30g)} al giorno negli ultimi 30 giorni`}
      </p>
      <ToneBar t={t} />
    </div>
  );
}

function TitleRow({ t }: { t: UmoreTitolo }) {
  return (
    <li className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 border-t border-border py-1.5 text-sm">
      <span className="flex flex-wrap items-center gap-2">
        <span className="num font-medium">{t.simbolo}</span>
        {t.in_portafoglio && <span className="text-xs text-muted">in posizione</span>}
        {t.storico && t.segnali.map((s) => (
          <StatusBadge key={s} tone="warn">{SEGNALE[s]}</StatusBadge>
        ))}
      </span>
      <span className="num text-xs text-muted">
        {`${t.menzioni} menzioni · tono ${tone2(t.tono_medio)}`}
        {!t.storico && " · storico in costruzione"}
      </span>
    </li>
  );
}

/** «Umore dei social»: Bluesky only (never Reddit), today. */
export function UmoreTile() {
  const { data, isError } = useGpuUmore();
  const alerts = data?.titoli.filter((t) => t.avviso && t.storico) ?? [];
  const others = data?.titoli.filter((t) => !alerts.includes(t)).slice(0, Math.max(0, MAX_TITLES - alerts.length)) ?? [];
  return (
    <Tile title="Umore dei social" icon={MessageCircle} badge={<TileBadge>{data?.fonte ?? "Bluesky"}</TileBadge>} to="/elaborazioni-gpu" linkText="Apri Elaborazioni GPU">
      {isError ? (
        <Quiet error>Umore dei social non disponibile</Quiet>
      ) : !data ? (
        <Quiet>Caricamento…</Quiet>
      ) : (
        <>
          <div className="grid grid-cols-2 gap-3">
            <Stat value={data.oggi.raccolti} label="post raccolti oggi" />
            <Stat value={data.oggi.letti} label="letti dal modello locale" />
          </div>
          {data.fermo && <Quiet>{`Fermo: ${data.fermo}`}</Quiet>}
          {alerts.map((t) => (
            <Alert key={t.simbolo} t={t} />
          ))}
          {others.length > 0 ? (
            <ul aria-label="Titoli di cui si parla oggi">
              {others.map((t) => (
                <TitleRow key={t.simbolo} t={t} />
              ))}
            </ul>
          ) : (
            alerts.length === 0 && <Quiet>Nessun titolo letto oggi</Quiet>
          )}
          <span className="text-xs text-muted">
            {data.ultimo_giro_at ? `Ultimo giro alle ${formatClock(data.ultimo_giro_at)}` : "Nessun giro ancora"}
          </span>
        </>
      )}
    </Tile>
  );
}
