/**
 * The panel «Regista della scheda» inside «Adesso» (owner 11/12): the one queue of SMTrading's requests to the home
 * PC's GPU (`newsllm.regista`). The model on the card, the requests running and waiting by job (with their priority
 * class), the bench holding the whole card, the last model switches and today's count. Read from the «Adesso» poll.
 */
import type { GpuRegista, GpuRichiesta } from "@/api/hooks/gpu";
import { StatusBadge } from "@/components/StatusBadge";
import { formatClock } from "@/lib/format";

/** "41 s", "2 min 5 s", "1 h 3 min" */
function durata(s: number): string {
  const n = Math.max(0, Math.round(s));
  if (n < 60) return `${n} s`;
  if (n < 3600) return `${Math.floor(n / 60)} min${n % 60 ? ` ${n % 60} s` : ""}`;
  const m = Math.floor((n % 3600) / 60);
  return `${Math.floor(n / 3600)} h${m ? ` ${m} min` : ""}`;
}

const clock = (iso: string | null | undefined, now: Date) => (iso ? formatClock(iso, now) : "—");

function Richieste({ items, testId, waiting }: { items: GpuRichiesta[]; testId: string; waiting: boolean }) {
  if (items.length === 0) {
    return <p className="text-sm text-muted" data-testid={testId}>nessuna richiesta</p>;
  }
  return (
    <ul className="space-y-0.5 text-sm" data-testid={testId}>
      {items.map((x, i) => (
        <li key={`${x.lavoro}-${i}`}>
          {x.etichetta}
          {waiting && <span className="text-muted"> ({x.classe})</span>}
          {" · "}
          <span className="font-mono text-xs">{x.modello}</span>
          {" · "}
          {waiting ? `in attesa da ${durata(x.attesa_s ?? 0)}` : `da ${durata(x.da_s ?? 0)}`}
        </li>
      ))}
    </ul>
  );
}

export function Regista({ r }: { r: GpuRegista }) {
  const now = new Date();
  if (!r.attivo) {
    return (
      <div className="space-y-1" data-testid="regista">
        <h3 className="text-sm font-semibold">Regista della scheda</h3>
        <p className="text-sm text-muted">
          Coda non leggibile: le richieste vanno dirette al modello, senza turni.
        </p>
      </div>
    );
  }
  const cambi = r.cambi ?? [];
  return (
    <div className="space-y-2" data-testid="regista">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-semibold">Regista della scheda</h3>
        <span className="text-xs text-muted">
          una coda per tutti i lavori: un cambio di modello solo quando conviene
        </span>
      </div>
      {r.banco && (
        <p className="text-sm" data-testid="regista-banco">
          <StatusBadge tone="warn">
            Banco di prova in corso ({r.banco.chi}, dalle {clock(r.banco.dal, now)})
          </StatusBadge>
          <span className="text-muted"> — gli altri lavori saltano il giro o aspettano</span>
        </p>
      )}
      <div className="grid gap-3 md:grid-cols-2">
        <div className="space-y-1">
          <div className="flex flex-wrap justify-between gap-x-4 text-sm">
            <span className="text-muted">Modello sulla scheda</span>
            <span data-testid="regista-modello" className="text-right">
              {r.modello ? (
                <>
                  <span className="font-mono text-xs">{r.modello}</span> dalle {clock(r.caricato_dal, now)}
                </>
              ) : (
                "nessuno"
              )}
            </span>
          </div>
          <div className="text-sm text-muted">In corso</div>
          <Richieste items={r.in_corso ?? []} testId="regista-in-corso" waiting={false} />
          <div className="text-sm text-muted">In coda</div>
          <Richieste items={r.in_coda ?? []} testId="regista-in-coda" waiting />
        </div>
        <div className="space-y-1">
          <div className="flex flex-wrap justify-between gap-x-4 text-sm">
            <span className="text-muted">Cambi di modello oggi</span>
            <span data-testid="regista-cambi-oggi">{r.cambi_oggi ?? 0}</span>
          </div>
          <div className="text-sm text-muted">Ultimi cambi</div>
          {cambi.length === 0 ? (
            <p className="text-sm text-muted" data-testid="regista-cambi">nessun cambio</p>
          ) : (
            <ul className="space-y-0.5 text-sm" data-testid="regista-cambi">
              {cambi.slice(0, 5).map((c, i) => (
                <li key={`${c.at}-${i}`}>
                  <span className="text-xs text-muted">{clock(c.at, now)}</span>{" "}
                  <span className="font-mono text-xs">{c.da ?? "—"}</span> →{" "}
                  <span className="font-mono text-xs">{c.a ?? "banco"}</span> · {c.perche}
                  {c.lavoro ? ` (${c.lavoro})` : ""}
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </div>
  );
}
