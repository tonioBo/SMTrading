/**
 * «Sensori del PC» (Matteo 11/12): the Windows host's temperatures, fans, power and loads as the worker job reads them
 * from LibreHardwareMonitor every 5 minutes. At a glance: the verdict and what is not ok on top, then one card per
 * part (big values coloured by their threshold, min/max, a 24-hour line, a short explanation). The page refreshes
 * itself just after each reading and when the tab is back; a viewer reads it too.
 */
import { CircuitBoard, Cpu, Fan, HardDrive, MonitorCog, RefreshCw, type LucideIcon } from "lucide-react";
import { useSensoriPc, type PcSensor, type PcSensorGroup, type PcSensors } from "@/api/hooks/sensori";
import { PageHeader } from "@/components/PageHeader";
import { StatusBadge } from "@/components/StatusBadge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { formatClock } from "@/lib/format";
import { sparkPoints } from "@/lib/marketsV2";
import { VERDICT_LABEL, fanStopped, formatSensor, historyPoints, problems, stateStroke, stateText, stateTone } from "@/lib/sensori";
import { cn } from "@/lib/utils";

const ICONS: Record<PcSensorGroup["chiave"], LucideIcon> = {
  cpu: Cpu,
  gpu: MonitorCog,
  scheda_madre: CircuitBoard,
  dischi: HardDrive,
  ventole: Fan,
};

function Spark({ points, stato, label }: { points: [string, number][] | undefined; stato: PcSensor["stato"]; label: string }) {
  const pts = sparkPoints(historyPoints(points), 120, 28);
  if (!pts) return null;
  return (
    <svg viewBox="0 0 120 28" className="mt-1 h-7 w-full" preserveAspectRatio="none" role="img" aria-label={`Ultime 24 ore: ${label}`}>
      <polyline points={pts} fill="none" strokeWidth="1.5" className={stateStroke(stato)} vectorEffect="non-scaling-stroke" />
    </svg>
  );
}

function Tile({ s, history }: { s: PcSensor; history: PcSensors["storia"] }) {
  const stopped = fanStopped(s);
  return (
    <div className="min-w-0 rounded-md border border-border/60 p-3" data-testid={`sensore-${s.id}`}>
      <div className="truncate text-xs text-muted" title={s.nome}>
        {s.etichetta}
      </div>
      <div className={cn("num text-2xl font-semibold leading-tight", stateText(s.stato), stopped && "text-warn")}>{formatSensor(s.valore, s.unita)}</div>
      <div className="text-xs text-muted">
        {stopped ? "ferma: prima girava" : `min ${formatSensor(s.minimo, s.unita)} · max ${formatSensor(s.massimo, s.unita)}`}
      </div>
      {s.storia && <Spark points={history[s.id]} stato={s.stato} label={s.etichetta} />}
    </div>
  );
}

function GroupCard({ g, history }: { g: PcSensorGroup; history: PcSensors["storia"] }) {
  const Icon = ICONS[g.chiave] ?? Cpu;
  return (
    <Card role="region" aria-label={g.titolo} className={cn(g.stato === "attenzione" && "border-warn/60", g.stato === "caldo" && "border-loss/60")}>
      <CardHeader className="flex flex-row items-start justify-between gap-2 space-y-0 pb-3">
        <div className="min-w-0">
          <CardTitle className="flex items-center gap-2 text-base">
            <Icon className="h-4 w-4 shrink-0 text-muted" aria-hidden />
            {g.titolo}
          </CardTitle>
          {g.hardware.length > 0 && <p className="mt-1 truncate text-xs text-muted">{g.hardware.join(" · ")}</p>}
        </div>
        <StatusBadge tone={stateTone(g.stato)}>{VERDICT_LABEL[g.stato]}</StatusBadge>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="grid grid-cols-2 gap-2">
          {g.principali.map((s) => (
            <Tile key={s.id} s={s} history={history} />
          ))}
        </div>
        <p className="text-sm text-muted">{g.spiegazione}</p>
        {g.altri.length > 0 && (
          <details className="text-sm">
            <summary className="cursor-pointer text-muted">{`Altri sensori (${g.altri.length})`}</summary>
            <dl className="mt-2 grid grid-cols-[minmax(0,1fr)_auto] gap-x-4 gap-y-0.5">
              {g.altri.map((s) => (
                <div key={s.id} className="contents">
                  <dt className="truncate text-muted" title={s.nome}>
                    {s.etichetta}
                  </dt>
                  <dd className={cn("num text-right", stateText(s.stato))}>{formatSensor(s.valore, s.unita)}</dd>
                </div>
              ))}
            </dl>
          </details>
        )}
      </CardContent>
    </Card>
  );
}

function Summary({ data }: { data: PcSensors }) {
  const issues = problems(data);
  return (
    <Card role="region" aria-label="Stato complessivo">
      <CardContent className="flex flex-col gap-3 pt-6 sm:flex-row sm:items-start">
        <StatusBadge tone={stateTone(data.verdetto)} className="self-start px-3 py-1 text-sm">
          {VERDICT_LABEL[data.verdetto]}
        </StatusBadge>
        {data.verdetto === "sconosciuto" ? (
          <p className="text-sm">Nessuna lettura ancora: la prima arriva entro {data.ogni_minuti} minuti dall'avvio del worker.</p>
        ) : issues.length === 0 ? (
          <p className="text-sm">Temperature e ventole nella norma.</p>
        ) : (
          <ul className="list-disc space-y-0.5 pl-5 text-sm" aria-label="Da controllare">
            {issues.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}

export default function SensoriPc() {
  const { data, isError, isFetching, refetch } = useSensoriPc();
  return (
    <div className="space-y-6">
      <PageHeader title="Sensori del PC">
        <div className="flex flex-wrap items-center gap-2">
          {data?.letto_at && <span className="text-xs text-muted">{`Ultimo aggiornamento ${formatClock(data.letto_at)}`}</span>}
          <Button size="sm" variant="outline" onClick={() => void refetch()} disabled={isFetching} aria-label="Aggiorna">
            <RefreshCw className={cn(isFetching && "animate-spin")} />
            <span className="max-sm:sr-only">Aggiorna</span>
          </Button>
        </div>
      </PageHeader>
      {isError && <p className="text-loss">Impossibile leggere i sensori del PC</p>}
      {!data ? (
        !isError && <p className="text-sm text-muted">Caricamento…</p>
      ) : (
        <>
          {!data.raggiungibile && data.aggiornato_at && (
            <div role="alert" className="rounded-lg border border-loss/60 bg-loss/10 p-4 text-sm">
              <p className="font-semibold text-loss">LibreHardwareMonitor non risponde{data.errore ? ` (${data.errore})` : ""}.</p>
              <p className="mt-1">
                {`Ultimo tentativo alle ${formatClock(data.aggiornato_at)}. Controlla che sul PC LibreHardwareMonitor sia aperto con il server web attivo (porta 8085).`}
                {data.letto_at ? ` Sotto c'è l'ultima lettura riuscita, delle ${formatClock(data.letto_at)}.` : ""}
              </p>
            </div>
          )}
          <Summary data={data} />
          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
            {data.gruppi.map((g) => (
              <GroupCard key={g.chiave} g={g} history={data.storia} />
            ))}
          </div>
          <p className="text-xs text-muted">{`Letti dal PC ogni ${data.ogni_minuti} minuti; la pagina si aggiorna da sola. I grafici mostrano le ultime 24 ore.`}</p>
        </>
      )}
    </div>
  );
}
